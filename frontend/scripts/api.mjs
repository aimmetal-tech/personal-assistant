import { execFileSync } from "node:child_process";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import process from "node:process";
import openapiTS, { astToString } from "openapi-typescript";
import { format } from "prettier";

const schema = execFileSync(
  "uv",
  ["run", "--locked", "python", "-X", "utf8", "-m", "web.application.openapi"],
  {
    cwd: join(import.meta.dirname, "../.."),
    encoding: "utf8",
    windowsHide: true,
    stdio: ["ignore", "pipe", "inherit"],
  },
);
const ast = await openapiTS(JSON.parse(schema), {
  alphabetize: true,
  defaultNonNullable: false,
});
const source = await format(
  "// Generated from FastAPI by pnpm run api:generate. Do not edit.\n" +
    astToString(ast),
  { parser: "typescript" },
);
const dir = join(import.meta.dirname, "../src/api");
const file = join(dir, "generated.ts");
if (process.argv.includes("--check")) {
  if ((await readFile(file, "utf8")) !== source) {
    throw new Error(
      "接口类型已变化，请在 frontend/ 运行 pnpm run api:generate",
    );
  }
} else {
  await mkdir(dir, { recursive: true });
  await writeFile(file, source);
}
