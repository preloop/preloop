// Both independently published plugins compile the same maintenance protocol.
import { copyFileSync } from "node:fs";
copyFileSync(new URL("./sidecar-maintenance.ts", import.meta.url), "src/maintenance.generated.ts");
