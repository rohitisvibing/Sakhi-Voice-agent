import { IntelShell } from "@/components/intel/Shell";
import { Failures } from "@/components/intel/Failures";

export default function Page() {
  return (
    <IntelShell demo={false}>
      <Failures />
    </IntelShell>
  );
}
