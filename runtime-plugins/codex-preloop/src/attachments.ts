// Prompt attachments: download each file with the agent bearer token, write
// it under the session workspace, and hand images to Codex as image input.
// Other files are referenced by path in the prompt text.

import fs from "node:fs/promises";
import path from "node:path";

export const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;
export const MAX_ATTACHMENTS = 5;
const IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/gif", "image/webp"]);

export type PromptAttachment = {
  attachment_id?: string;
  filename?: string;
  content_type?: string;
  size?: number;
  url?: string;
};

export type PreparedAttachments = {
  /** Absolute paths of images, sent as image input items. */
  images: string[];
  /** Absolute paths of every saved file, images included. */
  files: string[];
  /** Prompt text with the saved file paths appended. */
  text: string;
};

export type FetchLike = (
  url: string,
  init: { headers: Record<string, string>; signal?: AbortSignal },
) => Promise<{
  ok: boolean;
  status: number;
  headers: { get(name: string): string | null };
  arrayBuffer(): Promise<ArrayBuffer>;
}>;

/** A file name safe to join under the attachments directory. */
export function sanitizeFilename(name: string): string {
  const base = path.basename(name.replace(/\\/g, "/"));
  const cleaned = base.replace(/[^A-Za-z0-9._-]/g, "_").replace(/^\.+/, "");
  return (cleaned || "file").slice(0, 120);
}

/** Resolve a possibly relative attachment URL against the control origin. */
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

/** Download URL for an attachment, pinned to the control server's origin. */
export function attachmentUrl(url: string, controlWsUrl?: string): string {
  if (!controlWsUrl) throw new Error("attachments need the control server url");
  const base = new URL(controlWsUrl);
  base.protocol = base.protocol === "ws:" ? "http:" : "https:";
  return attachmentContentUrl(url, base.origin);
}

export function isImageAttachment(attachment: PromptAttachment): boolean {
  return IMAGE_TYPES.has((attachment.content_type ?? "").toLowerCase().split(";")[0].trim());
}

/**
 * Download the attachments into `<workspace>/.preloop/attachments/` and
 * return the image paths plus the prompt text that names the saved files.
 */
export async function prepareAttachments(
  attachments: PromptAttachment[] | undefined,
  text: string,
  workspace: string,
  bearerToken: string | undefined,
  controlWsUrl: string | undefined,
  fetcher: FetchLike = fetch as unknown as FetchLike,
): Promise<PreparedAttachments> {
  const list = Array.isArray(attachments) ? attachments : [];
  if (list.length === 0) return { images: [], files: [], text };
  if (list.length > MAX_ATTACHMENTS) {
    throw new Error(`at most ${MAX_ATTACHMENTS} attachments are allowed per prompt`);
  }
  const directory = path.join(workspace, ".preloop", "attachments");
  await fs.mkdir(directory, { recursive: true });
  const images: string[] = [];
  const files: string[] = [];
  for (const attachment of list) {
    if (!attachment.url) throw new Error("attachment is missing its url");
    if ((attachment.size ?? 0) > MAX_ATTACHMENT_BYTES) {
      throw new Error(`attachment ${attachment.filename ?? ""} exceeds 10 MB`);
    }
    const response = await fetcher(attachmentUrl(attachment.url, controlWsUrl), {
      headers: bearerToken ? { Authorization: `Bearer ${bearerToken}` } : {},
    });
    if (!response.ok) {
      throw new Error(`attachment download failed (HTTP ${response.status})`);
    }
    const declared = Number(response.headers.get("content-length") ?? "0");
    if (declared > MAX_ATTACHMENT_BYTES) {
      throw new Error(`attachment ${attachment.filename ?? ""} exceeds 10 MB`);
    }
    const body = Buffer.from(await response.arrayBuffer());
    if (body.length > MAX_ATTACHMENT_BYTES) {
      throw new Error(`attachment ${attachment.filename ?? ""} exceeds 10 MB`);
    }
    const id = sanitizeFilename(attachment.attachment_id ?? "attachment");
    const file = path.join(directory, `${id}-${sanitizeFilename(attachment.filename ?? "file")}`);
    await fs.writeFile(file, body, { mode: 0o600 });
    files.push(file);
    if (isImageAttachment(attachment)) images.push(file);
  }
  const lines = files.map((file) => `- ${file}`).join("\n");
  const prefix = text.trim() ? `${text}\n\n` : "";
  return { images, files, text: `${prefix}Attached files:\n${lines}` };
}
