import fs from "node:fs/promises";
import path from "node:path";

import type { SdkContentBlock } from "./sessions.js";

/** Largest attachment the sidecar downloads. */
export const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;
/** Most attachments one prompt may carry. */
export const MAX_ATTACHMENTS = 5;

/** Image types the Claude API accepts as image input. */
const IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/gif", "image/webp"]);

export type PromptAttachment = {
  attachment_id?: string;
  filename?: string;
  content_type?: string;
  size?: number;
  url?: string;
};

export type PreparedAttachments = {
  /** Image blocks for the SDK user message. */
  images: SdkContentBlock[];
  /** Absolute paths of non-image files written into the workspace. */
  files: string[];
};

export type FetchLike = (
  url: string,
  init: { headers: Record<string, string> },
) => Promise<{
  ok: boolean;
  status: number;
  headers?: { get(name: string): string | null };
  arrayBuffer(): Promise<ArrayBuffer>;
}>;

/** File name safe to write: no directories, no leading dots, bounded. */
export function sanitizeFilename(name: string | undefined): string {
  const base = path.basename(String(name ?? "").replace(/\\/g, "/"));
  const cleaned = base.replace(/[^A-Za-z0-9._-]/g, "_").replace(/^\.+/, "");
  return (cleaned || "attachment").slice(0, 120);
}

const ATTACHMENT_CONTENT_PATH =
  /^\/api\/v1\/agents\/([A-Za-z0-9_-]+)\/control\/attachments\/([A-Za-z0-9_-]+)\/content$/;

/**
 * The only URL an attachment may be fetched from: the Preloop server's
 * attachment content route. The bearer token must never reach another host,
 * so the request URL is rebuilt from the configured origin and the two ids
 * instead of using the server-sent string.
 */
export function attachmentContentUrl(raw: string, origin: string): string {
  const parsed = new URL(raw, origin);
  const match = ATTACHMENT_CONTENT_PATH.exec(parsed.pathname);
  if (parsed.origin !== origin || !match) {
    throw new Error("attachment url is not a Preloop attachment on this server");
  }
  const agentId = encodeURIComponent(match[1]!);
  const attachmentId = encodeURIComponent(match[2]!);
  return `${origin}/api/v1/agents/${agentId}/control/attachments/${attachmentId}/content`;
}

/**
 * HTTP origin of the Preloop API, derived from the control WebSocket URL.
 * Attachment URLs must live there: the agent bearer token is only ever sent
 * to the server it already authenticates with.
 */
export function apiOrigin(controlWsUrl: string): string {
  const url = new URL(controlWsUrl);
  url.protocol = url.protocol === "ws:" ? "http:" : "https:";
  return url.origin;
}

/**
 * Download prompt attachments with the agent bearer token. Images become
 * SDK image blocks; other files are written under
 * `<workspace>/.preloop/attachments/<id>-<name>`.
 */
export async function prepareAttachments(
  attachments: PromptAttachment[],
  options: {
    controlWsUrl: string;
    bearerToken: string;
    workspace: string;
    fetch?: FetchLike;
  },
): Promise<PreparedAttachments> {
  if (attachments.length > MAX_ATTACHMENTS) {
    throw new Error(`too many attachments (${attachments.length}, max ${MAX_ATTACHMENTS})`);
  }
  const doFetch = options.fetch ?? (globalThis.fetch as unknown as FetchLike);
  const origin = apiOrigin(options.controlWsUrl);
  const prepared: PreparedAttachments = { images: [], files: [] };
  for (const [index, attachment] of attachments.entries()) {
    const name = sanitizeFilename(attachment.filename);
    if (typeof attachment.size === "number" && attachment.size > MAX_ATTACHMENT_BYTES) {
      throw new Error(`attachment ${name} exceeds ${MAX_ATTACHMENT_BYTES} bytes`);
    }
    if (!attachment.url) {
      throw new Error(`attachment ${name} has no url`);
    }
    const response = await doFetch(attachmentContentUrl(attachment.url, origin), {
      headers: { Authorization: `Bearer ${options.bearerToken}` },
    });
    if (!response.ok) {
      throw new Error(`attachment ${name} download failed (HTTP ${response.status})`);
    }
    const data = Buffer.from(await response.arrayBuffer());
    if (data.length > MAX_ATTACHMENT_BYTES) {
      throw new Error(`attachment ${name} exceeds ${MAX_ATTACHMENT_BYTES} bytes`);
    }
    const contentType = (
      attachment.content_type ??
      response.headers?.get("content-type") ??
      ""
    )
      .split(";")[0]
      .trim()
      .toLowerCase();
    if (IMAGE_TYPES.has(contentType)) {
      prepared.images.push({
        type: "image",
        source: { type: "base64", media_type: contentType, data: data.toString("base64") },
      });
      continue;
    }
    const id = sanitizeFilename(attachment.attachment_id ?? String(index + 1));
    const dir = path.join(options.workspace, ".preloop", "attachments");
    await fs.mkdir(dir, { recursive: true });
    const target = path.join(dir, `${id}-${name}`);
    await fs.writeFile(target, data);
    prepared.files.push(target);
  }
  return prepared;
}

/** Prompt text with written attachment paths appended. */
export function withAttachmentPaths(text: string, files: string[]): string {
  if (!files.length) return text;
  const list = files.map((file) => `- ${file}`).join("\n");
  return `${text}${text ? "\n\n" : ""}Attached files:\n${list}`;
}
