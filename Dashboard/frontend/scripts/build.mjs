import { mkdir, copyFile, stat } from "node:fs/promises";
import { gzipSync } from "node:zlib";
import { readFile } from "node:fs/promises";
const root = new URL("../", import.meta.url);
await mkdir(new URL("dist/", root), { recursive: true });
let bytes = 0;
for (const name of [
  "index.html",
  "app.js",
  "format.js",
  "styles.css",
  "favicon.svg",
]) {
  await copyFile(new URL(name, root), new URL("dist/" + name, root));
  bytes += (await stat(new URL(name, root))).size;
}
const js = Buffer.concat(
  await Promise.all(
    ["app.js", "format.js"].map((name) => readFile(new URL(name, root))),
  ),
);
const gzip = gzipSync(js).length;
if (gzip > 150000) throw new Error("Startup JavaScript exceeds 150 KB gzip");
console.log(
  `Built static frontend: ${bytes} bytes; startup JS ${gzip} bytes gzip. Proxy /api to the independent backend.`,
);
