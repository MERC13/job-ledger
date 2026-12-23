import Link from "../ui/link";

export default function NotFound() {
  return (
    <section className="notice">
      <h1>Not found</h1>
      <p>
        No page or posting has this address. <Link href="/">Back to Apply next</Link>.
      </p>
    </section>
  );
}
