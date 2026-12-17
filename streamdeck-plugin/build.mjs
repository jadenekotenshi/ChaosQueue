// Bundles src/plugin.ts into the .sdPlugin folder. Stream Deck runs bin/plugin.js with its own Node.js.
import { build } from "esbuild";
import { mkdirSync, writeFileSync } from "node:fs";

const out = "com.angelwreck.chaosqueue.sdPlugin/bin";
mkdirSync(out, { recursive: true });
await build({
  entryPoints: ["src/plugin.ts"],
  outfile: `${out}/plugin.js`,
  bundle: true,
  platform: "node",
  format: "esm",
  target: "node24",
  sourcemap: false,
  minify: false,
  legalComments: "none",
  logLevel: "info",
});
writeFileSync(`${out}/package.json`, '{ "type": "module" }\n');   // so Node treats plugin.js as an ES module
