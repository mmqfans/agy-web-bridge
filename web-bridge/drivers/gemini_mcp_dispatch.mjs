#!/usr/bin/env node
/**
 * Adapter bridging agy-web-bridge LocalCDPEngine -> external @ferrianes/gemini-mcp GeminiDriver.
 * Usage: node gemini_mcp_dispatch.mjs --cdp-port <port> --prompt-file <path> [--attach <file> ...] [--new-chat] [--timeout <sec>]
 */
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { resolveGeminiMcpDist } from "./_resolve_dist.mjs";

function parseArgs(argv) {
  const out = { port: "9322", promptFile: "", attachments: [], newChat: false, timeout: 180 };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--cdp-port" && argv[i + 1]) out.port = argv[++i];
    else if (a === "--prompt-file" && argv[i + 1]) out.promptFile = argv[++i];
    else if (a === "--attach" && argv[i + 1]) out.attachments.push(resolve(argv[++i]));
    else if (a === "--new-chat") out.newChat = true;
    else if (a === "--timeout" && argv[i + 1]) out.timeout = Number(argv[++i]) || 180;
  }
  return out;
}

const args = parseArgs(process.argv.slice(2));
if (!args.promptFile || !existsSync(args.promptFile)) {
  console.error(`Prompt file not found: ${args.promptFile}`);
  process.exit(1);
}

process.env.GEMINI_MCP_CDP_PORT = String(args.port);

let distPath;
try {
  distPath = resolveGeminiMcpDist(import.meta.url);
} catch (err) {
  console.error(err instanceof Error ? err.message : String(err));
  process.exit(1);
}

try {
  const prompt = readFileSync(args.promptFile, "utf-8");
  const { GeminiDriver } = await import(pathToFileURL(distPath).href);
  const driver = new GeminiDriver();

  const res =
    args.attachments.length > 0
      ? await driver.uploadAndChat({
          file_paths: args.attachments,
          prompt,
          new_chat: args.newChat,
          timeout_seconds: args.timeout,
        })
      : await driver.chat({
          prompt,
          new_chat: args.newChat,
          timeout_seconds: args.timeout,
        });

  process.stdout.write((res?.response || "") + "\n");
  process.exit(0);
} catch (err) {
  const msg = err instanceof Error ? err.message : String(err);
  if (/not signed in/i.test(msg)) {
    console.error(msg);
    process.exit(4);
  }
  if (/limit|too many requests|429/i.test(msg)) {
    console.error(msg);
    process.exit(42);
  }
  console.error(msg);
  process.exit(1);
}
