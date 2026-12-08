import Link from "next/link";

export default function NotFound() {
  return (
    <main className="grid min-h-dvh place-items-center px-6 text-center">
      <div>
        <h1 className="font-serif text-[3rem] leading-[0.95] tracking-[-0.01em] text-ink">Nothing here</h1>
        <p className="mt-3 text-body text-ink-2">This link doesn&apos;t lead to a page.</p>
        <Link href="/" className="mt-6 inline-block text-body text-ink underline decoration-ink-3 underline-offset-4 hover:decoration-ink">
          Go to Sakhi
        </Link>
      </div>
    </main>
  );
}
