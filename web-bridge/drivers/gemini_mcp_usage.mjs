#!/usr/bin/env node
/**
 * Adapter bridging agy-web-bridge cdp_usage.py -> external @ferrianes/gemini-mcp GeminiDriver.getUsage().
 * Usage: node gemini_mcp_usage.mjs --port <cdp_port> [--url <url>]
 */
import { pathToFileURL } from "node:url";
import { resolveGeminiMcpDist } from "./_resolve_dist.mjs";

function parseArgs(argv) {
  const out = { port: "9322" };
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--port" && argv[i + 1]) out.port = argv[++i];
    else if (argv[i] === "--url" && argv[i + 1]) i++;
  }
  return out;
}

const args = parseArgs(process.argv.slice(2));
process.env.GEMINI_MCP_CDP_PORT = String(args.port);

let distPath;
try {
  distPath = resolveGeminiMcpDist(import.meta.url);
} catch (err) {
  console.error(err instanceof Error ? err.message : String(err));
  process.exit(1);
}

try {
  const { GeminiDriver } = await import(pathToFileURL(distPath).href);
  const driver = new GeminiDriver();
  const info = await driver.getUsage();

  const curPct = info?.current_usage?.percentage || "";
  const curReset = info?.current_usage?.resets_at || "";
  const wkPct = info?.weekly_limit?.percentage || "";
  const wkReset = info?.weekly_limit?.resets_at || "";

  let text = "";
  if (curPct && curPct !== "N/A") {
    text += `Current usage ${curPct}\n${curReset}\n`;
  }
  if (wkPct && wkPct !== "N/A") {
    text += `Weekly limit ${wkPct}\n${wkReset}\n`;
  }
  if (!text.trim()) {
    text = info?.raw_summary || "";
  }

  process.stdout.write(
    JSON.stringify({
      url: "https://gemini.google.com/usage",
      plan: info?.plan || "Unknown",
      text,
    }) + "\n"
  );
  process.exit(0);
} catch (err) {
  const msg = err instanceof Error ? err.message : String(err);
  if (/not signed in/i.test(msg)) {
    process.stdout.write(
      JSON.stringify({ url: "https://gemini.google.com/usage", text: "auth_expired" }) + "\n"
    );
    process.exit(0);
  }
  console.error(msg);
  process.exit(1);
}
