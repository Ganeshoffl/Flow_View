public class Main {
    public static void main(String[] args) {
        int found = 0;
        for (int i = 0; i < 10; i++) {
            if (i == 2) {
                found = 15;
                break;
            }
        }
        System.out.println(found);
    }
}
