public class Main {
    public static void main(String[] args) {
        int total = 0;
        int i = 0;
        for (; i < 500; i++) {
            total += i;
        }
        i -= 1;
        System.out.println(total);
    }
}
