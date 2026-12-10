import { copyFile, mkdir } from "node:fs/promises";

const assets = new URL("./assets/", import.meta.url);
await mkdir(assets, { recursive: true });
await Promise.all([
  copyFile(new URL("../bms_notifier/web/index.html", import.meta.url), new URL("index.html", assets)),
  copyFile(new URL("../bms_notifier/data/hyderabad_cinemas.json", import.meta.url), new URL("hyderabad_cinemas.json", assets)),
]);
