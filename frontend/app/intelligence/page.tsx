import { IntelShell } from "@/components/intel/Shell";
import { Overview } from "@/components/intel/Overview";

export default function Page() {
  return (
    <IntelShell demo={false}>
      <Overview />
    </IntelShell>
  );
}
