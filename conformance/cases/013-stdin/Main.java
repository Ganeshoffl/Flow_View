import java.util.Scanner;

public class Main {
    public static void main(String[] args) {
        Scanner input = new Scanner(System.in);
        System.out.print("Name: "); System.out.flush();
        String name = input.nextLine();
        System.out.print("Age: "); System.out.flush();
        int age = Integer.parseInt(input.nextLine());
        System.out.println(name + " " + age);
    }
}
