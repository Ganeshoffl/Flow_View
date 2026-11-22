public class Main {
    static class Node {
        int value;
        Node next;
        Node(int n) { value = n; }
    }
    public static void main(String[] args) {
        Node first = new Node(1);
        Node second = new Node(2);
        Node third = new Node(3);
        first.next = second;
        second.next = third;
        System.out.println(first.next.next.value);
    }
}
