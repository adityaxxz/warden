import Link from "next/link";

export default function NotFound() {
  return (
    <main className="mx-auto max-w-xl px-4 py-20 text-center">
      <h1 className="text-3xl font-semibold">Not found</h1>
      <p className="mt-3 text-muted">This page does not exist, or it belongs to an account you are not signed in as.</p>
      <Link href="/jobs" className="mt-6 inline-block text-accent underline">Go to your jobs</Link>
    </main>
  );
}
