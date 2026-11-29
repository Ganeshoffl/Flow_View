import type { ReactNode } from "react";
import type { Language } from "@flow-view/trace-schema";

import { ENTRY_NAMES } from "./workspace.js";

export function WorkspacePanel({ language, modules, active, tabs, dirty, dirtyFiles,
  editing, onSelect, onCloseTab, onCreate, onRename, onDelete, onUpload, children }: {
  readonly language: Language;
  readonly modules: Readonly<Record<string, string>>;
  readonly active: string;
  readonly tabs: readonly string[];
  readonly dirty: boolean;
  readonly dirtyFiles: ReadonlySet<string>;
  readonly editing: boolean;
  readonly onSelect: (path: string) => void;
  readonly onCloseTab: (path: string) => void;
  readonly onCreate: (path: string) => void;
  readonly onRename: (oldPath: string, newPath: string) => void;
  readonly onDelete: (path: string) => void;
  readonly onUpload: (files: FileList) => void;
  readonly children: ReactNode;
}) {
  const main = ENTRY_NAMES[language];
  const suggested = { python: "helper.py", javascript: "helper.js", c: "helper.c",
    cpp: "helper.cpp", java: "Helper.java" }[language];
  const paths = Object.keys(modules).sort();
  return (
    <div className="fv-workspace">
      <aside className="fv-workspace-tree" aria-label="Workspace files">
        <div className="fv-workspace-heading">WORKSPACE{dirty ? " *" : ""}</div>
        <button type="button" className={active === main && editing ? "is-primary" : ""}
          onClick={() => onSelect(main)}>{main}{dirtyFiles.has(main) ? " *" : ""}</button>
        <div className="fv-workspace-folder">
          <strong>MODULES</strong>
          <button type="button" aria-label="Create module file" title="Create a source file in MODULES"
            onClick={() => {
              const name = window.prompt(`New ${language} source file in MODULES:`, suggested);
              if (name !== null) onCreate(name.startsWith("MODULES/") ? name : `MODULES/${name}`);
            }}>New</button>
          <label className="fv-workspace-upload" title="Upload source files into MODULES">
            Upload
            <input type="file" multiple aria-label="Upload module files"
              onChange={(event) => {
                const files = event.target.files;
                if (files?.length) onUpload(files);
                event.target.value = "";
              }} />
          </label>
        </div>
        <div className="fv-workspace-files">
          {paths.map((path) => (
            <div className="fv-workspace-file" key={path}>
              <button type="button" className={active === path && editing ? "is-primary" : ""}
                title={path} onClick={() => onSelect(path)}>
                {path.slice("MODULES/".length)}{dirtyFiles.has(path) ? " *" : ""}
              </button>
              <button type="button" aria-label={`Rename ${path}`} title="Rename file" onClick={() => {
                const next = window.prompt("Rename MODULES source file:", path);
                if (next !== null && next !== path) onRename(path, next.startsWith("MODULES/") ? next : `MODULES/${next}`);
              }}>↗</button>
              <button type="button" aria-label={`Delete ${path}`} title="Delete file"
                onClick={() => { if (window.confirm(`Delete ${path}?`)) onDelete(path); }}>×</button>
            </div>
          ))}
        </div>
      </aside>
      <div className="fv-workspace-content">
        {editing ? <div className="fv-workspace-tabs" role="tablist" aria-label="Open source files">
          {tabs.map((path) => <div className="fv-workspace-tab" key={path}>
            <button type="button" role="tab" aria-selected={active === path}
              onClick={() => onSelect(path)}>{path}{dirtyFiles.has(path) ? " *" : ""}</button>
            {path !== main ? <button type="button" aria-label={`Close tab ${path}`}
              onClick={() => onCloseTab(path)}>×</button> : null}
          </div>)}
        </div> : null}
        <div className="fv-workspace-view">{children}</div>
      </div>
    </div>
  );
}
