public class Main {
    static int later() { return 42; }
    public static void main(String[] args) {
        Integer result = null;
        try {
            throw new IllegalArgumentException("handled");
        } catch (IllegalArgumentException error) {
            // The program continues after this catch.
        }
        int check = later();
        System.out.println("null " + check);
    }
}
