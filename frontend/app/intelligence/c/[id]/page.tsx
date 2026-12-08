import { Suspense } from "react";
import { IntelShell } from "@/components/intel/Shell";
import { Debugger } from "@/components/intel/Debugger";

export default function Page({ params }: PageProps<"/intelligence/c/[id]">) {
  return (
    <IntelShell demo={false}>
      <Suspense fallback={<div className="h-dvh bg-bg" />}>{params.then(({ id }) => <Debugger id={id} />)}</Suspense>
    </IntelShell>
  );
}
