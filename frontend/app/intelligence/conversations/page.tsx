import { IntelShell } from "@/components/intel/Shell";
import { Explorer } from "@/components/intel/Explorer";

export default function Page() {
  return (
    <IntelShell demo={false}>
      <Explorer />
    </IntelShell>
  );
}
