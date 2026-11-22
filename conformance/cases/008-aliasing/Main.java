import java.util.ArrayList;

public class Main {
    public static void main(String[] args) {
        ArrayList<Integer> first = new ArrayList<>();
        ArrayList<Integer> second = first;
        second.add(4);
        System.out.println(first.get(0));
    }
}
