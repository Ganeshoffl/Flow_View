import com.sun.jdi.*;
import com.sun.jdi.connect.*;
import com.sun.jdi.event.*;
import com.sun.jdi.request.*;
import javax.tools.ToolProvider;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.regex.*;

/** JDI observes the target JVM; no values or heap addresses are synthesized from source text. */
public class FlowViewJdi {
    /** Only explicit, bounded Java files beside Main.java may enter the temporary workspace. */
    static List<Path> workspaceSources(Path source, String requested) throws IOException {
        if (requested == null) return List.of();
        Path root = source.getParent().toRealPath();
        Path given = Paths.get(requested);
        Path directory = given.toRealPath();
        if (Files.isSymbolicLink(given) || !directory.equals(root.resolve("MODULES")))
            throw new IOException("--modules-dir must be MODULES beside Main.java");
        List<Path> files = new ArrayList<>();
        Set<String> names = new HashSet<>();
        long total = 0;
        try (java.util.stream.Stream<Path> paths = Files.walk(directory)) {
            for (Path path : (Iterable<Path>) paths.sorted()::iterator) {
                if (path.equals(directory)) continue;
                if (Files.isSymbolicLink(path) || !path.toRealPath().startsWith(directory))
                    throw new IOException("MODULES cannot contain symlinks or escaped files");
                String relative = root.relativize(path).toString().replace('\\', '/');
                String[] parts = relative.split("/");
                if (parts.length > 5 || relative.getBytes(StandardCharsets.UTF_8).length > 160)
                    throw new IOException("Invalid MODULES path: " + relative);
                for (int i = 1; i < parts.length - (Files.isDirectory(path) ? 0 : 1); i++)
                    if (!parts[i].matches("[A-Za-z_][A-Za-z0-9_]*"))
                        throw new IOException("Invalid MODULES directory: " + relative);
                if (Files.isDirectory(path)) continue;
                String file = parts[parts.length - 1];
                if (!Files.isRegularFile(path) || !file.matches("[A-Za-z_][A-Za-z0-9_]*\\.java")
                        || !names.add(relative.toLowerCase(Locale.ROOT)))
                    throw new IOException("Invalid or duplicate MODULES source: " + relative);
                long size = Files.size(path);
                total += size;
                if (files.size() >= 32 || size > 256 * 1024 || total > 1024 * 1024)
                    throw new IOException("MODULES exceeds the file count or source size limit");
                files.add(path);
            }
        }
        return files;
    }

    static Map<String, Object> record(Object... pairs) {
        Map<String, Object> result = new LinkedHashMap<>();
        for (int i = 0; i < pairs.length; i += 2) result.put((String) pairs[i], pairs[i + 1]);
        return result;
    }

    static String quote(String value) {
        StringBuilder out = new StringBuilder("\"");
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (c == '"' || c == '\\') out.append('\\').append(c);
            else if (c == '\n') out.append("\\n");
            else if (c == '\r') out.append("\\r");
            else if (c == '\t') out.append("\\t");
            else if (c < 32) out.append(String.format("\\u%04x", (int) c));
            else out.append(c);
        }
        return out.append('"').toString();
    }

    static String json(Object value) {
        if (value == null) return "null";
        if (value instanceof String) return quote((String) value);
        if (value instanceof Number || value instanceof Boolean) return value.toString();
        if (value instanceof Map) {
            List<String> fields = new ArrayList<>();
            ((Map<?, ?>) value).forEach((key, item) -> fields.add(quote(String.valueOf(key)) + ":" + json(item)));
            return "{" + String.join(",", fields) + "}";
        }
        if (value instanceof Iterable) {
            List<String> items = new ArrayList<>();
            for (Object item : (Iterable<?>) value) items.add(json(item));
            return "[" + String.join(",", items) + "]";
        }
        throw new IllegalArgumentException("Cannot encode debugger value: " + value.getClass());
    }

    static class Frame {
        final int id;
        final String func, path;
        final Map<String, Object> bindings = new LinkedHashMap<>();
        Frame(int id, String func, String path) { this.id = id; this.func = func; this.path = path; }
    }

    static class Branch {
        final int line, body;
        final String expression, kind, path;
        Branch(int line, int body, String expression, String kind, String path) {
            this.line = line; this.body = body; this.expression = expression;
            this.kind = kind; this.path = path;
        }
    }
    static class LoopDef {
        final int start, end, body;
        final String path;
        LoopDef(String path, int start, int end, int body) {
            this.path = path; this.start = start; this.end = end; this.body = body;
        }
    }
    static class LoopState {
        final int frame, region;
        final LoopDef definition;
        int iterations, lastLine;
        long firstPc = -1, lastPc = -1;
        LoopState(int frame, int region, LoopDef definition, int line) {
            this.frame = frame; this.region = region; this.definition = definition; this.lastLine = line;
        }
    }

    static class Fold {
        final StepRequest paused;
        final BreakpointRequest breakpoint;
        final LoopDef definition;
        final int frame, bound;
        final String counter;
        final Map<String, Object> before;
        Fold(StepRequest paused, BreakpointRequest breakpoint, LoopDef definition,
             int frame, int bound, String counter, Map<String, Object> before) {
            this.paused = paused; this.breakpoint = breakpoint; this.definition = definition;
            this.frame = frame; this.bound = bound; this.counter = counter; this.before = before;
        }
    }

    static class Trace {
        final Path source;
        final List<Path> moduleFiles;
        final Map<String, List<String>> sources = new LinkedHashMap<>();
        final Map<String, byte[]> sourceBytes = new LinkedHashMap<>();
        final Map<String, Boolean> userTypes = new HashMap<>();
        final String mainClass;
        final int maxSteps, wallMs, memoryMb, outputLimit;
        final String sessionId;
        final long started = System.nanoTime();
        final List<Frame> stack = new ArrayList<>();
        final Map<Long, Integer> ids = new HashMap<>();
        final Map<Integer, Map<String, Object>> slots = new HashMap<>();
        final Map<Integer, Integer> lengths = new HashMap<>();
        final List<String> sourceLines;
        final List<LoopDef> loopDefinitions = new ArrayList<>();
        final Map<String, LoopState> loops = new LinkedHashMap<>();
        final Map<Integer, Branch> branches = new HashMap<>();
        int nextRegion = 1;
        int seq = 0, step = 0, nextFrame = 0, nextObject = 1, outputBytes = 0;
        boolean finished = false;
        boolean outputCapped = false;
        volatile String lastStdout = "";
        String status = "ok";

        Trace(Path source, List<Path> moduleFiles, String sessionId, int maxSteps,
              int wallMs, int memoryMb, int outputLimit) throws IOException {
            this.source = source;
            this.moduleFiles = List.copyOf(moduleFiles);
            this.sessionId = sessionId;
            this.maxSteps = maxSteps;
            this.wallMs = wallMs;
            this.memoryMb = memoryMb;
            this.outputLimit = outputLimit;
            List<Path> all = new ArrayList<>();
            all.add(source);
            all.addAll(moduleFiles);
            for (Path file : all) {
                String path = source.getParent().relativize(file).toString().replace('\\', '/');
                sourceBytes.put(path, Files.readAllBytes(file));
                sources.put(path, Files.readAllLines(file, StandardCharsets.UTF_8));
            }
            this.sourceLines = sources.get(source.getFileName().toString());
            String entry = "Main";
            for (String text : sourceLines) {
                Matcher declared = Pattern.compile("^\\s*package\\s+([\\w.]+)\\s*;.*$").matcher(text);
                if (declared.matches()) { entry = declared.group(1) + ".Main"; break; }
            }
            this.mainClass = entry;
            for (Map.Entry<String, List<String>> file : sources.entrySet()) {
                List<String> lines = file.getValue();
                for (int i = 0; i < lines.size(); i++) {
                    if (!Pattern.compile("^\\s*(?:for|while)\\s*\\(").matcher(lines.get(i)).find()) continue;
                    int start = i + 1, end = start, braces = 0;
                    for (int j = i; j < lines.size(); j++) {
                        String text = lines.get(j);
                        braces += (int) text.chars().filter(c -> c == '{').count();
                        braces -= (int) text.chars().filter(c -> c == '}').count();
                        end = j + 1;
                        if (braces <= 0) break;
                    }
                    int body = end == start ? start : start + 1;
                    while (body < end && Set.of("", "{").contains(lines.get(body - 1).trim())) body++;
                    loopDefinitions.add(new LoopDef(file.getKey(), start, end, body));
                }
            }
        }

        synchronized void write(Map<String, Object> value) {
            System.out.println(json(value));
            System.out.flush();
        }
        double elapsed() { return Math.round((System.nanoTime() - started) / 10000.0) / 100.0; }
        synchronized void emit(String type, Object... payload) {
            if (finished) return;
            Map<String, Object> event = record("seq", seq++, "t", type, "ms", elapsed());
            event.putAll(record(payload));
            if (Set.of("step_line", "frame_push", "frame_pop", "branch", "jump",
                    "exception_raise", "exception_catch", "collapse").contains(type)) event.put("step", step++);
            write(event);
            Object value = event.get("value");
            boolean known = !(value instanceof Map && ((Map<?, ?>) value).containsKey("unavailable"));
            String metric = type.equals("var_set") && known ? "assignment"
                : type.equals("frame_push") ? "call"
                : type.equals("obj_new") ? "allocation"
                : type.equals("obj_set") && known ? "write" : null;
            if (metric != null) emit("metric", "name", metric, "delta", 1);
        }
        void header() throws Exception {
            List<Object> files = new ArrayList<>();
            for (Map.Entry<String, byte[]> sourceFile : sourceBytes.entrySet()) {
                byte[] data = sourceFile.getValue();
                byte[] digest = MessageDigest.getInstance("SHA-256").digest(data);
                StringBuilder hex = new StringBuilder();
                for (byte b : digest) hex.append(String.format("%02x", b & 0xff));
                files.add(record("path", sourceFile.getKey(), "sha256", hex.toString(),
                    "line_count", new String(data, StandardCharsets.UTF_8).split("\\n", -1).length));
            }
            write(record("schema", "flow_view/trace@1", "session", record(
                "id", sessionId, "language", "java", "language_version", System.getProperty("java.version"),
                "adapter_version", "0.1.0", "profile", "full",
                "source_files", files,
                "entry", record("path", source.getFileName().toString(), "line", 1),
                "limits", record("max_steps", maxSteps, "wall_ms", wallMs, "memory_mb", memoryMb, "output_bytes", outputLimit),
                "started_at", Instant.now().toString(),
                "guards_active", List.of("JDI source stepping", "trace step budget", "JVM heap ceiling"))));
        }
        synchronized void finish(String outcome, int exitCode) {
            if (finished) return;
            for (int i = stack.size() - 1; i >= 0; i--) {
                closeLoops(stack.get(i).id, outcome.equals("ok") ? "return" : "exception");
                emit("frame_pop", "frame", stack.get(i).id, "reason", outcome.equals("ok") ? "implicit" : "exception");
            }
            stack.clear();
            emit("run_end", "status", outcome, "steps", step, "duration_ms", elapsed(), "exit_code", exitCode);
            finished = true;
        }
        synchronized void output(String type, byte[] bytes, int count) {
            if (finished) return;
            int available = Math.min(count, Math.max(0, outputLimit - outputBytes));
            if (available > 0) {
                String text = new String(bytes, 0, available, StandardCharsets.UTF_8).replace("\r\n", "\n");
                outputBytes += available;
                if (type.equals("stdout")) {
                    String tail = lastStdout + text;
                    lastStdout = tail.substring(tail.lastIndexOf('\n') + 1);
                    if (lastStdout.length() > 120) lastStdout = lastStdout.substring(lastStdout.length() - 120);
                }
                emit(type, "text", text);
            }
            if (available < count && !outputCapped) {
                outputCapped = true;
                emit("note", "level", "warn", "text", "Output truncated at " + outputLimit + " bytes.");
            }
        }
        Thread pump(InputStream stream, String type) {
            Thread worker = new Thread(() -> {
                byte[] data = new byte[4096];
                try {
                    for (int count; (count = stream.read(data)) != -1;) output(type, data, count);
                } catch (IOException ignored) { /* VM termination closes the pipe. */ }
            }, "flow-view-" + type);
            worker.setDaemon(true);
            worker.start();
            return worker;
        }
        String path(Location location) {
            try {
                String reported = location.sourcePath().replace('\\', '/');
                if (sources.containsKey(reported)) return reported;
                String main = source.getFileName().toString();
                String type = location.declaringType().name();
                if (location.sourceName().equals(main)
                        && (type.equals(mainClass) || type.startsWith(mainClass + "$"))) return main;
                // A default-package class may physically live under MODULES but JDI reports only
                // its basename. Resolve only a unique recorded filename; never guess between two.
                if (!reported.contains("/")) {
                    String match = null;
                    for (String candidate : sources.keySet()) {
                        if (!candidate.endsWith("/" + reported)) continue;
                        if (match != null) return null;
                        match = candidate;
                    }
                    return match;
                }
            } catch (AbsentInformationException ignored) { /* No source is better than a false path. */ }
            return null;
        }
        boolean user(Location location) { return path(location) != null; }
        boolean userType(ReferenceType type) {
            Boolean known = userTypes.get(type.name());
            if (known != null) return known;
            boolean found = type.name().equals(mainClass) || type.name().startsWith(mainClass + "$");
            if (!found) {
                try {
                    for (String candidate : type.sourcePaths(null))
                        if (sources.containsKey(candidate.replace('\\', '/'))) { found = true; break; }
                } catch (AbsentInformationException ignored) { /* Not a recorded user class. */ }
            }
            userTypes.put(type.name(), found);
            return found;
        }
        int frame() { return stack.isEmpty() ? 0 : stack.get(stack.size() - 1).id; }
        void closeLoops(int frame, String reason) {
            List<String> keys = new ArrayList<>(loops.keySet());
            Collections.reverse(keys);
            for (String key : keys) {
                LoopState state = loops.get(key);
                if (state.frame != frame) continue;
                loops.remove(key);
                emit("loop_exit", "region", state.region, "iterations", state.iterations,
                     "reason", reason, "frame", frame);
            }
        }
        void control(int frame, int line, long pc, String path) {
            List<String> lines = sources.get(path);
            if (lines == null || line < 1 || line > lines.size()) return;
            List<String> keys = new ArrayList<>(loops.keySet());
            Collections.reverse(keys);
            for (String key : keys) {
                LoopState state = loops.get(key);
                if (state.frame != frame || state.definition.path.equals(path)
                        && line >= state.definition.start && line <= state.definition.end) continue;
                loops.remove(key);
                String previous = sources.get(state.definition.path).get(state.lastLine - 1).trim();
                String reason = previous.matches("^break\\s*;.*") ? "break" : "condition";
                if (reason.equals("break")) emit("jump", "kind", "break", "frame", frame,
                    "line", state.lastLine, "path", state.definition.path, "target_line", line);
                emit("loop_exit", "region", state.region, "iterations", state.iterations,
                     "reason", reason, "frame", frame);
            }
            for (LoopDef definition : loopDefinitions) {
                if (!definition.path.equals(path) || line < definition.start || line > definition.end) continue;
                String key = frame + ":" + path + ":" + definition.start;
                LoopState state = loops.get(key);
                if (state == null) {
                    state = new LoopState(frame, nextRegion++, definition, line);
                    loops.put(key, state);
                    emit("loop_enter", "region", state.region, "line_start", definition.start,
                         "line_end", definition.end, "frame", frame);
                }
                if (line == definition.body && pc >= 0) {
                    boolean newIteration = state.firstPc < 0 || pc == state.firstPc && state.lastPc != pc;
                    if (state.firstPc < 0) state.firstPc = pc;
                    if (newIteration) {
                        emit("loop_iter", "region", state.region, "i", state.iterations, "frame", frame);
                        emit("metric", "name", "iteration", "delta", 1, "region", state.region);
                        state.iterations++;
                    }
                }
                state.lastLine = line;
                state.lastPc = pc;
            }
            Branch waiting = branches.get(frame);
            if (waiting != null && (waiting.line != line || !waiting.path.equals(path))) {
                emit("branch", "frame", frame, "line", waiting.line, "path", waiting.path,
                    "kind", waiting.kind, "expr", waiting.expression,
                    "outcome", waiting.path.equals(path) && line == waiting.body ? "taken" : "not_taken");
                branches.remove(frame);
            }
            Matcher condition = Pattern.compile("^\\s*(?:}\\s*)?(else\\s+)?if\\s*\\((.*)\\)\\s*\\{?\\s*$")
                .matcher(lines.get(line - 1));
            if (condition.matches() && !branches.containsKey(frame)) {
                int body = line + 1;
                while (body <= lines.size() && lines.get(body - 1).trim().isEmpty()) body++;
                branches.put(frame, new Branch(line, body, condition.group(2).trim(),
                    condition.group(1) == null ? "if" : "elif", path));
            }
        }

        Fold prepareFold(ThreadReference thread, Location location,
                         EventRequestManager requests, StepRequest paused) throws AbsentInformationException {
            int line = location.lineNumber();
            String file = path(location);
            List<String> lines = sources.get(file);
            if (lines == null || line < 1 || line > lines.size() || paused == null) return null;
            Matcher counted = Pattern.compile(
                "^\\s*for\\s*\\(\\s*;\\s*(\\w+)\\s*<\\s*(\\d+)\\s*;\\s*\\1\\s*\\+\\+\\s*\\)\\s*\\{\\s*$")
                .matcher(lines.get(line - 1));
            if (!counted.matches() || Integer.parseInt(counted.group(2)) < 100) return null;
            LoopDef definition = null;
            for (LoopDef candidate : loopDefinitions)
                if (candidate.path.equals(file) && candidate.start == line) definition = candidate;
            if (definition == null) return null;
            for (int at = line; at < definition.end - 1; at++)
                if (!lines.get(at).matches("^\\s*\\w+\\s*\\+=\\s*\\w+\\s*;\\s*$")) return null;
            int after = definition.end + 1;
            while (after <= lines.size() && lines.get(after - 1).trim().isEmpty()) after++;
            if (after > lines.size()) return null;
            List<Location> locations = location.declaringType().locationsOfLine(after);
            if (locations.isEmpty() || stack.isEmpty()) return null;
            Frame frame = stack.get(stack.size() - 1);
            Object encoded = frame.bindings.get(counted.group(1));
            if (!(encoded instanceof Map) || !(((Map<?, ?>) encoded).get("prim") instanceof Number)) return null;
            BreakpointRequest breakpoint = requests.createBreakpointRequest(locations.get(0));
            breakpoint.enable();
            paused.disable();
            return new Fold(paused, breakpoint, definition, frame.id,
                Integer.parseInt(counted.group(2)), counted.group(1), new LinkedHashMap<>(frame.bindings));
        }
        void applyFold(Fold fold, ThreadReference thread) throws Exception {
            StackFrame top = thread.frame(0);
            Map<String, Object> after = new LinkedHashMap<>();
            for (LocalVariable local : top.visibleVariables()) {
                if (fold.before.containsKey(local.name()))
                    after.put(local.name(), value(top.getValue(local), 0));
            }
            Object first = ((Map<?, ?>) fold.before.get(fold.counter)).get("prim");
            Object last = ((Map<?, ?>) after.getOrDefault(fold.counter, Map.of())).get("prim");
            int iterations = last instanceof Number ? ((Number) last).intValue() - ((Number) first).intValue() : 0;
            if (iterations < 100 || iterations > fold.bound)
                throw new IllegalStateException("JDI counted loop did not match observed bounds");
            List<Object> effects = new ArrayList<>();
            for (Map.Entry<String, Object> before : fold.before.entrySet()) {
                Object changed = after.get(before.getKey());
                if (changed != null && !Objects.equals(changed, before.getValue()))
                    effects.add(record("kind", "var", "frame", fold.frame, "key", before.getKey(),
                        "before", before.getValue(), "after", changed));
            }
            if (effects.isEmpty()) throw new IllegalStateException("Counted loop had no scalar effects");
            Frame saved = stack.get(stack.size() - 1);
            LoopState region = loops.get(fold.frame + ":" + fold.definition.path + ":" + fold.definition.start);
            if (region == null) throw new IllegalStateException("Counted loop has no active region");
            int sequence = seq;
            emit("collapse", "region", region.region, "from_seq", sequence, "to_seq", sequence,
                 "iterations", iterations, "from_iter", 0, "to_iter", iterations - 1,
                 "effects", effects, "metrics", record("iteration", iterations), "frame", fold.frame);
            saved.bindings.putAll(after);
            region.iterations = iterations;
        }

        Map<String, Object> value(Value input, int depth) {
            if (input == null) return record("prim", null);
            if (input instanceof BooleanValue) return record("prim", ((BooleanValue) input).value());
            if (input instanceof CharValue) return record("prim", String.valueOf(((CharValue) input).value()));
            if (input instanceof ByteValue) return record("prim", ((ByteValue) input).value());
            if (input instanceof ShortValue) return record("prim", ((ShortValue) input).value());
            if (input instanceof IntegerValue) return record("prim", ((IntegerValue) input).value());
            if (input instanceof LongValue) {
                long number = ((LongValue) input).value();
                return Math.abs((double) number) > 9007199254740991.0
                    ? record("prim", Long.toString(number), "bigint", true) : record("prim", number);
            }
            if (input instanceof FloatValue || input instanceof DoubleValue) {
                double number = input instanceof FloatValue ? ((FloatValue) input).value() : ((DoubleValue) input).value();
                return record("prim", Double.isNaN(number) ? "nan" : Double.isInfinite(number) ? (number > 0 ? "inf" : "-inf") : number);
            }
            if (input instanceof StringReference) return record("prim", ((StringReference) input).value());
            if (input instanceof ObjectReference) {
                ObjectReference boxed = (ObjectReference) input;
                if (Set.of("java.lang.Integer", "java.lang.Long", "java.lang.Boolean", "java.lang.Double",
                           "java.lang.Float", "java.lang.Short", "java.lang.Byte", "java.lang.Character")
                        .contains(boxed.referenceType().name())) {
                    Field field = boxed.referenceType().fieldByName("value");
                    if (field != null) return value(boxed.getValue(field), depth + 1);
                }
                ObjectReference object = (ObjectReference) input;
                int id = ids.computeIfAbsent(object.uniqueID(), ignored -> nextObject++);
                if (!slots.containsKey(id)) announce(object, id, depth);
                else scanObject(object, id, depth);
                return record("ref", id);
            }
            return record("unavailable", "JDI value cannot be represented");
        }
        void announce(ObjectReference object, int id, int depth) {
            String type = object.referenceType().name();
            String kind = object instanceof ArrayReference ? "array"
                : type.equals("java.util.ArrayList") ? "list"
                : type.equals("java.util.HashMap") ? "map"
                : type.startsWith("java.") || type.startsWith("jdk.") ? "opaque" : "instance";
            int length = 0;
            if (object instanceof ArrayReference) length = ((ArrayReference) object).length();
            else if (kind.equals("list") || kind.equals("map")) {
                Field size = object.referenceType().fieldByName("size");
                if (size != null && object.getValue(size) instanceof IntegerValue)
                    length = ((IntegerValue) object.getValue(size)).value();
            }
            Map<String, Object> values = new LinkedHashMap<>();
            slots.put(id, values); // reserve before walking cycles
            lengths.put(id, length);
            if (Set.of("array", "list", "map").contains(kind))
                emit("obj_new", "obj", id, "kind", kind, "type_name", type, "length", length);
            else emit("obj_new", "obj", id, "kind", kind, "type_name", type);
            if (!kind.equals("opaque")) scanObject(object, id, depth);
        }
        void scanObject(ObjectReference object, int id, int depth) {
            if (depth > 3 || slots.size() > 500) return;
            String type = object.referenceType().name();
            boolean list = type.equals("java.util.ArrayList");
            boolean map = type.equals("java.util.HashMap");
            if ((type.startsWith("java.") || type.startsWith("jdk.")) && !list && !map) return;
            Map<String, Object> previous = slots.get(id);
            int beforeLength = lengths.getOrDefault(id, 0);
            Map<String, Object> current = new LinkedHashMap<>();
            try {
                if (object instanceof ArrayReference) {
                    ArrayReference array = (ArrayReference) object;
                    for (int i = 0; i < Math.min(array.length(), 24); i++)
                        current.put(Integer.toString(i), value(array.getValue(i), depth + 1));
                } else if (list || map) {
                    Field sizeField = object.referenceType().fieldByName("size");
                    int length = ((IntegerValue) object.getValue(sizeField)).value();
                    if (beforeLength != length) {
                        emit("obj_resize", "obj", id, "length", length, "prev_length", beforeLength);
                        lengths.put(id, length);
                    }
                    Field backing = object.referenceType().fieldByName(list ? "elementData" : "table");
                    Value data = backing == null ? null : object.getValue(backing);
                    if (data instanceof ArrayReference) {
                        ArrayReference array = (ArrayReference) data;
                        if (list) {
                            for (int i = 0; i < Math.min(length, 24); i++)
                                current.put(Integer.toString(i), value(array.getValue(i), depth + 1));
                        } else {
                            Set<Long> visited = new HashSet<>();
                            for (int i = 0; i < array.length() && current.size() < 24; i++) {
                                Value entry = array.getValue(i);
                                while (entry instanceof ObjectReference && current.size() < 24) {
                                    ObjectReference node = (ObjectReference) entry;
                                    if (!visited.add(node.uniqueID())) break;
                                    Field key = node.referenceType().fieldByName("key");
                                    Field item = node.referenceType().fieldByName("value");
                                    Field next = node.referenceType().fieldByName("next");
                                    if (key == null || item == null || next == null) break;
                                    Map<String, Object> label = value(node.getValue(key), depth + 1);
                                    String keyName = label.containsKey("prim") ? String.valueOf(label.get("prim"))
                                        : "object#" + label.getOrDefault("ref", "unavailable");
                                    current.put(keyName, value(node.getValue(item), depth + 1));
                                    entry = node.getValue(next);
                                }
                            }
                        }
                    }
                } else {
                    for (Field field : object.referenceType().allFields()) {
                        if (field.isStatic() || current.size() >= 24) continue;
                        current.put(field.name(), value(object.getValue(field), depth + 1));
                    }
                }
            } catch (ObjectCollectedException | VMDisconnectedException error) { return; }
            for (Map.Entry<String, Object> item : current.entrySet()) {
                Object old = previous.get(item.getKey());
                if (!Objects.equals(old, item.getValue())) {
                    boolean appended = list && old == null && item.getKey().matches("\\d+")
                        && Integer.parseInt(item.getKey()) >= beforeLength
                        && lengths.getOrDefault(id, 0) > beforeLength;
                    Map<String, Object> event = record("obj", id, "key", item.getKey(),
                        "value", item.getValue(), "op", appended ? "append" : "set");
                    if (old != null) event.put("prev", old);
                    emit("obj_set", event.entrySet().stream().flatMap(e -> java.util.stream.Stream.of(e.getKey(), e.getValue())).toArray());
                }
            }
            for (String key : previous.keySet()) if (!current.containsKey(key))
                emit("obj_set", "obj", id, "key", key, "value", record("prim", null), "prev", previous.get(key), "op", "delete");
            previous.clear();
            previous.putAll(current);
        }
        void step(ThreadReference thread, Location location) {
            String file = path(location);
            if (file == null) return;
            int line = location.lineNumber();
            if (line <= 0 || line > sources.get(file).size()) return;
            try {
                List<StackFrame> active = thread.frames();
                int userDepth = 0;
                for (StackFrame current : active) if (user(current.location())) userDepth++;
                while (stack.size() > userDepth) {
                    Frame abandoned = stack.remove(stack.size() - 1);
                    closeLoops(abandoned.id, "exception");
                    emit("frame_pop", "frame", abandoned.id, "reason", "exception");
                }
                control(frame(), line, location.codeIndex(), file);
                emit("step_line", "frame", frame(), "path", file, "line", line);
                int index = 0;
                for (StackFrame current : active) {
                    if (!user(current.location()) || index >= stack.size()) continue;
                    Frame saved = stack.get(stack.size() - 1 - index++);
                    List<LocalVariable> locals = current.visibleVariables();
                    Map<String, Object> seen = new LinkedHashMap<>();
                    for (LocalVariable local : locals) {
                        Map<String, Object> encoded = value(current.getValue(local), 0);
                        seen.put(local.name(), encoded);
                        Object before = saved.bindings.get(local.name());
                        if (!Objects.equals(before, encoded)) {
                            Map<String, Object> payload = record("frame", saved.id, "name", local.name(),
                                "value", encoded, "scope", local.isArgument() ? "param" : "local", "declared", before == null);
                            if (before != null) payload.put("prev", before);
                            emit("var_set", payload.entrySet().stream().flatMap(e -> java.util.stream.Stream.of(e.getKey(), e.getValue())).toArray());
                        }
                    }
                    int statics = 0;
                    for (Field field : current.location().declaringType().allFields()) {
                        if (!field.isStatic() || !userType(field.declaringType()) || statics++ >= 24) continue;
                        String name = seen.containsKey(field.name())
                            ? field.declaringType().name() + "." + field.name() : field.name();
                        Map<String, Object> encoded = value(field.declaringType().getValue(field), 0);
                        seen.put(name, encoded);
                        Object before = saved.bindings.get(name);
                        if (!Objects.equals(before, encoded)) {
                            Map<String, Object> payload = record("frame", saved.id, "name", name,
                                "value", encoded, "scope", "static", "declared", before == null);
                            if (before != null) payload.put("prev", before);
                            emit("var_set", payload.entrySet().stream().flatMap(e -> java.util.stream.Stream.of(e.getKey(), e.getValue())).toArray());
                        }
                    }
                    for (Map.Entry<String, Object> old : saved.bindings.entrySet()) if (!seen.containsKey(old.getKey()))
                        emit("var_del", "frame", saved.id, "name", old.getKey(), "prev", old.getValue());
                    saved.bindings.clear();
                    saved.bindings.putAll(seen);
                }
            } catch (AbsentInformationException | IncompatibleThreadStateException | InvalidStackFrameException error) {
                emit("note", "level", "warn", "text", "JDI could not read a frame: " + error.getClass().getSimpleName());
            }
        }
    }

    static void run(Trace trace) throws Exception {
        Path folder = trace.source.getParent();
        ByteArrayOutputStream diagnostics = new ByteArrayOutputStream();
        List<String> compilerArgs = new ArrayList<>(List.of(
            "-proc:none", "-g", "-d", folder.toString(), "-classpath", folder.toString()));
        for (String path : trace.sources.keySet()) compilerArgs.add(folder.resolve(path).toString());
        int compiled = ToolProvider.getSystemJavaCompiler().run(
            null, diagnostics, diagnostics, compilerArgs.toArray(new String[0]));
        if (compiled != 0) {
            trace.emit("note", "level", "warn", "text", "Java compilation failed: " + diagnostics.toString(StandardCharsets.UTF_8));
            trace.finish("error", compiled);
            return;
        }
        LaunchingConnector launcher = Bootstrap.virtualMachineManager().defaultConnector();
        Map<String, Connector.Argument> config = launcher.defaultArguments();
        config.get("main").setValue(trace.mainClass);
        config.get("options").setValue("-cp \"" + folder + "\" -Xmx" + Math.max(64, trace.memoryMb) + "m -Dfile.encoding=UTF-8");
        VirtualMachine vm = launcher.launch(config);
        Process target = vm.process();
        Thread stdout = trace.pump(target.getInputStream(), "stdout");
        Thread stderr = trace.pump(target.getErrorStream(), "stderr");
        EventRequestManager requests = vm.eventRequestManager();
        MethodEntryRequest entry = requests.createMethodEntryRequest();
        MethodExitRequest exit = requests.createMethodExitRequest();
        for (String prefix : List.of("java.*", "javax.*", "sun.*", "jdk.*", "com.sun.*")) {
            entry.addClassExclusionFilter(prefix);
            exit.addClassExclusionFilter(prefix);
        }
        entry.enable();
        exit.enable();
        ExceptionRequest exceptions = requests.createExceptionRequest(null, true, true);
        exceptions.enable();
        for (String name : List.of("java.util.Scanner", "java.io.BufferedReader")) {
            MethodEntryRequest input = requests.createMethodEntryRequest();
            input.addClassFilter(name);
            input.enable();
        }
        boolean ended = false;
        Map<Long, StepRequest> stepRequests = new HashMap<>();
        Map<Long, Fold> folds = new HashMap<>();
        BufferedReader answers = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        try {
            while (!ended) {
                if (trace.step >= trace.maxSteps || trace.elapsed() >= trace.wallMs) {
                    trace.emit("note", "level", "warn", "text", "Java execution budget reached.");
                    trace.finish(trace.step >= trace.maxSteps ? "step_limit" : "timeout", 1);
                    try { vm.exit(1); } catch (VMDisconnectedException ignored) { /* Already stopped. */ }
                    break;
                }
                EventSet set = vm.eventQueue().remove(50);
                if (set == null) continue;
                for (Event event : set) {
                    if (event instanceof VMStartEvent) {
                        ThreadReference thread = ((VMStartEvent) event).thread();
                        StepRequest step = requests.createStepRequest(thread, StepRequest.STEP_LINE, StepRequest.STEP_INTO);
                        for (String prefix : List.of("java.*", "javax.*", "sun.*", "jdk.*", "com.sun.*"))
                            step.addClassExclusionFilter(prefix);
                        step.enable();
                        stepRequests.put(thread.uniqueID(), step);
                    } else if (event instanceof MethodEntryEvent) {
                        MethodEntryEvent arrived = (MethodEntryEvent) event;
                        String type = arrived.method().declaringType().name();
                        String method = arrived.method().name();
                        boolean reading = type.equals("java.util.Scanner")
                            && Set.of("nextLine", "nextInt", "next", "nextDouble").contains(method)
                            || type.equals("java.io.BufferedReader") && method.equals("readLine");
                        boolean callerUser = false;
                        Location callerLocation = null;
                        if (reading) {
                            try {
                                callerLocation = arrived.thread().frame(1).location();
                                callerUser = trace.user(callerLocation);
                            } catch (IncompatibleThreadStateException | IndexOutOfBoundsException ignored) { }
                        }
                        if (reading && callerUser) {
                            if (trace.lastStdout.isEmpty()) Thread.sleep(10); // let the output pipe publish a flushed prompt
                            trace.emit("stdin_request", "frame", trace.frame(),
                                "line", Math.max(1, callerLocation.lineNumber()), "path", trace.path(callerLocation),
                                "prompt", trace.lastStdout.isEmpty() ? "Input requested" : trace.lastStdout);
                            trace.lastStdout = "";
                            String line = answers.readLine();
                            if (line == null) line = "";
                            vm.process().getOutputStream().write((line + "\n").getBytes(StandardCharsets.UTF_8));
                            vm.process().getOutputStream().flush();
                            trace.emit("stdin_response", "text", line, "source", "interactive");
                        } else if (trace.user(arrived.location())) {
                            String function = arrived.method().isConstructor()
                                ? arrived.method().declaringType().name() : method;
                            int depth = 0;
                            for (Frame existing : trace.stack) if (existing.func.equals(function)) depth++;
                            String file = trace.path(arrived.location());
                            Frame frame = new Frame(trace.nextFrame++, function, file);
                            List<Object> arguments = new ArrayList<>();
                            try {
                                StackFrame top = arrived.thread().frame(0);
                                for (LocalVariable argument : arrived.method().arguments())
                                    arguments.add(record("name", argument.name(),
                                        "value", trace.value(top.getValue(argument), 0)));
                            } catch (AbsentInformationException | IncompatibleThreadStateException error) {
                                trace.emit("note", "level", "warn", "text", "JDI could not read method arguments.");
                            }
                            Map<String, Object> push = record("frame", frame.id, "func", function, "args", arguments,
                                "kind", arrived.method().isConstructor() ? "constructor" : arrived.method().isStatic() ? "user" : "method",
                                "recursion_depth", depth, "line", Math.max(1, arrived.location().lineNumber()),
                                "path", file);
                            if (!trace.stack.isEmpty()) push.put("caller", trace.frame());
                            trace.stack.add(frame);
                            trace.emit("frame_push", push.entrySet().stream().flatMap(e -> java.util.stream.Stream.of(e.getKey(), e.getValue())).toArray());
                        }
                    } else if (event instanceof StepEvent) {
                        StepEvent stepped = (StepEvent) event;
                        trace.step(stepped.thread(), stepped.location());
                        int line = stepped.location().lineNumber();
                        String file = trace.path(stepped.location());
                        boolean inLoop = file != null && trace.loopDefinitions.stream()
                            .anyMatch(loop -> loop.path.equals(file) && loop.start <= line && line <= loop.end);
                        int wanted = inLoop ? StepRequest.STEP_MIN : StepRequest.STEP_LINE;
                        StepRequest previous = stepRequests.get(stepped.thread().uniqueID());
                        if (previous != null && trace.user(stepped.location())) {
                            Fold prepared;
                            try { prepared = trace.prepareFold(stepped.thread(), stepped.location(), requests, previous); }
                            catch (AbsentInformationException ignored) { prepared = null; }
                            if (prepared != null) {
                                folds.put(stepped.thread().uniqueID(), prepared);
                                continue;
                            }
                        }
                        if (previous != null && previous.size() != wanted) {
                            requests.deleteEventRequest(previous);
                            StepRequest replacement = requests.createStepRequest(
                                stepped.thread(), wanted, StepRequest.STEP_INTO);
                            for (String prefix : List.of("java.*", "javax.*", "sun.*", "jdk.*", "com.sun.*"))
                                replacement.addClassExclusionFilter(prefix);
                            replacement.enable();
                            stepRequests.put(stepped.thread().uniqueID(), replacement);
                        }
                    } else if (event instanceof BreakpointEvent) {
                        BreakpointEvent hit = (BreakpointEvent) event;
                        Fold folded = folds.get(hit.thread().uniqueID());
                        if (folded != null && hit.request().equals(folded.breakpoint)) {
                            requests.deleteEventRequest(folded.breakpoint);
                            trace.applyFold(folded, hit.thread());
                            folds.remove(hit.thread().uniqueID());
                            folded.paused.enable();
                            trace.step(hit.thread(), hit.location());
                        }
                    } else if (event instanceof MethodExitEvent) {
                        MethodExitEvent returning = (MethodExitEvent) event;
                        if (trace.user(returning.location()) && !trace.stack.isEmpty()) {
                            Frame frame = trace.stack.remove(trace.stack.size() - 1);
                            trace.closeLoops(frame.id, "return");
                            Map<String, Object> pop = record("frame", frame.id, "reason", "return");
                            if (!returning.method().returnTypeName().equals("void")) {
                                try { pop.put("return_value", trace.value(returning.returnValue(), 0)); }
                                catch (UnsupportedOperationException ignored) { /* JVM cannot expose return value. */ }
                            }
                            trace.emit("frame_pop", pop.entrySet().stream().flatMap(e -> java.util.stream.Stream.of(e.getKey(), e.getValue())).toArray());
                        }
                    } else if (event instanceof ExceptionEvent) {
                        ExceptionEvent failure = (ExceptionEvent) event;
                        if (trace.user(failure.location())) {
                            String type = failure.exception().referenceType().name();
                            Field detail = failure.exception().referenceType().fieldByName("detailMessage");
                            Value detailValue = detail == null ? null : failure.exception().getValue(detail);
                            String message = detailValue instanceof StringReference
                                ? ((StringReference) detailValue).value() : "";
                            trace.emit("exception_raise", "type", type, "message", message,
                                "frame", trace.frame(), "line", Math.max(1, failure.location().lineNumber()),
                                "path", trace.path(failure.location()));
                            if (failure.catchLocation() == null) {
                                trace.status = type.equals("java.lang.OutOfMemoryError") ? "memory_limit" : "error";
                                List<Object> callStack = new ArrayList<>();
                                try {
                                    for (StackFrame observed : failure.thread().frames())
                                        if (trace.user(observed.location()))
                                            callStack.add(record("func", observed.location().method().name(),
                                                "path", trace.path(observed.location()),
                                                "line", Math.max(1, observed.location().lineNumber())));
                                } catch (IncompatibleThreadStateException ignored) { /* No readable frames. */ }
                                trace.emit("exception_uncaught", "type", type, "message", message,
                                    "stack", callStack);
                            } else if (trace.user(failure.catchLocation())) {
                                trace.emit("exception_catch", "handler_line", Math.max(1, failure.catchLocation().lineNumber()),
                                    "frame", trace.frame(), "path", trace.path(failure.catchLocation()));
                            }
                        }
                    } else if (event instanceof VMDeathEvent || event instanceof VMDisconnectEvent) {
                        ended = true;
                    }
                }
                try { set.resume(); } catch (VMDisconnectedException ignored) { ended = true; }
            }
        } finally {
            if (!target.waitFor(1, TimeUnit.SECONDS)) {
                target.destroyForcibly();
                target.waitFor(5, TimeUnit.SECONDS);
            }
            stdout.join(300);
            stderr.join(300);
            if (!trace.finished) trace.finish(trace.status, trace.status.equals("ok") ? 0 : 1);
        }
    }

    public static void main(String[] argv) throws Exception {
        Map<String, String> options = new HashMap<>();
        for (int i = 0; i + 1 < argv.length; i += 2) options.put(argv[i], argv[i + 1]);
        Path source = Paths.get(options.getOrDefault("--source", "Main.java")).toAbsolutePath();
        List<Path> modules = workspaceSources(source, options.get("--modules-dir"));
        Trace trace = new Trace(source, modules, options.getOrDefault("--session-id", "local"),
            Integer.parseInt(options.getOrDefault("--max-steps", "200000")),
            Integer.parseInt(options.getOrDefault("--wall-ms", "30000")),
            Integer.parseInt(options.getOrDefault("--memory-mb", "512")),
            Integer.parseInt(options.getOrDefault("--output-bytes", "1048576")));
        trace.header();
        trace.emit("run_start");
        try { run(trace); }
        catch (Exception error) {
            trace.emit("note", "level", "warn", "text", "Java debugger failed: " + error);
            trace.finish("error", 1);
        }
    }
}
