public class Main {
    static int fact(int n) {
        if (n < 2) return 1;
        return n * fact(n - 1);
    }
    public static void main(String[] args) {
        int answer = fact(4);
        System.out.println(answer);
    }
}
