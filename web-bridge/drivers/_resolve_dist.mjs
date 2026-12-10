import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

function expandHome(p) {
  if (!p) return "";
  if (p === "~") return homedir();
  if (p.startsWith("~/")) return join(homedir(), p.slice(2));
  return p;
}

/**
 * Resolve path to external @ferrianes/gemini-mcp dist/gemini.js.
 * - If GEMINI_MCP_DIST is explicitly set, validate it directly (no silent fallback).
 * - Otherwise probe documented ~/.agy-web-bridge path first, then sibling ../refs/ fallback.
 */
export function resolveGeminiMcpDist(callerMetaUrl) {
  const explicit = (process.env.GEMINI_MCP_DIST || "").trim();
  if (explicit) {
    const resolvedExplicit = resolve(expandHome(explicit));
    if (!existsSync(resolvedExplicit)) {
      throw new Error(`GEMINI_MCP_DIST is set but not found: ${resolvedExplicit}`);
    }
    return resolvedExplicit;
  }

  const scriptDir = dirname(fileURLToPath(callerMetaUrl));
  const candidates = [
    join(homedir(), ".agy-web-bridge", "refs", "gemini-mcp", "dist", "gemini.js"),
    resolve(scriptDir, "..", "..", "..", "refs", "gemini-mcp", "dist", "gemini.js"),
  ];

  for (const p of candidates) {
    if (existsSync(p)) return p;
  }
  throw new Error(
    `gemini-mcp dist not found. Set GEMINI_MCP_DIST or build @ferrianes/gemini-mcp. Checked:\n  - ${candidates.join("\n  - ")}`
  );
}
