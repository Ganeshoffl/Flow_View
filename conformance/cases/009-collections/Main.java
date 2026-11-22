import java.util.*;

public class Main {
    public static void main(String[] args) {
        ArrayList<Integer> nums = new ArrayList<>();
        nums.add(10); nums.add(20); nums.add(30);
        ArrayList<Integer> inner = new ArrayList<>();
        inner.add(9);
        ArrayList<ArrayList<Integer>> nested = new ArrayList<>();
        nested.add(inner);
        HashMap<String, Integer> map = new HashMap<>();
        map.put("a", 1);
        ArrayList<Integer> extra = new ArrayList<>();
        extra.add(0);
        System.out.println(nums.get(2) + " " + map.get("a") + " " + nested.get(0).get(0));
    }
}
