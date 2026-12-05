import fs from "node:fs";
import path from "node:path";

/** Attachment descriptor carried on a `send_message` command payload. */
export type PromptAttachment = {
  attachment_id?: string;
  filename?: string;
  content_type?: string;
  size?: number;
  url?: string;
};

/** OpenCode text part. */
export type TextPart = { type: "text"; text: string };

/** OpenCode file part: images go to the model as data URLs. */
export type FilePart = {
  type: "file";
  mime: string;
  url: string;
  filename?: string;
};

export type PromptPart = TextPart | FilePart;

export const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;
export const MAX_ATTACHMENTS = 5;

export type AttachmentFetch = (
  input: string,
  init?: { method?: string; headers?: Record<string, string> },
) => Promise<{
  ok: boolean;
  status: number;
  arrayBuffer?: () => Promise<ArrayBuffer>;
}>;

/** Strip directories and anything outside a conservative filename charset. */
export function sanitizeFilename(name: string): string {
  const base = path.basename(name.replace(/\\/g, "/"));
  const cleaned = base
    .replace(/[^A-Za-z0-9._-]/g, "_")
    .replace(/^\.+/, "")
    .slice(0, 100);
  return cleaned === "" ? "attachment" : cleaned;
}

/**
 * Download every attachment with the agent bearer token. Images become
 * OpenCode file parts (data URL + mime) so the model sees them; other files
 * are written under `<workspace>/.preloop/attachments/` and referenced by
 * absolute path in the returned `notes`, which the caller appends to the
 * prompt text.
 */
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

export async function materializeAttachments(
  attachments: PromptAttachment[],
  options: {
    fetchImpl: AttachmentFetch;
    bearerToken: string;
    workspace: string;
    baseUrl?: string;
  },
): Promise<{ parts: FilePart[]; notes: string[] }> {
  if (attachments.length > MAX_ATTACHMENTS) {
    throw new Error(
      `too many attachments: ${attachments.length} (max ${MAX_ATTACHMENTS})`,
    );
  }
  const parts: FilePart[] = [];
  const notes: string[] = [];
  for (const attachment of attachments) {
    if (!attachment.url) {
      throw new Error("attachment is missing its download url");
    }
    if (
      typeof attachment.size === "number" &&
      attachment.size > MAX_ATTACHMENT_BYTES
    ) {
      throw new Error(
        `attachment ${attachment.filename ?? attachment.attachment_id} exceeds 10 MB`,
      );
    }
    if (!options.baseUrl) {
      throw new Error("attachments need the Preloop server url");
    }
    const url = attachmentContentUrl(attachment.url, new URL(options.baseUrl).origin);
    const response = await options.fetchImpl(url, {
      method: "GET",
      headers: { authorization: `Bearer ${options.bearerToken}` },
    });
    if (!response.ok || !response.arrayBuffer) {
      throw new Error(`attachment download returned HTTP ${response.status}`);
    }
    const bytes = Buffer.from(await response.arrayBuffer());
    if (bytes.length > MAX_ATTACHMENT_BYTES) {
      throw new Error(
        `attachment ${attachment.filename ?? attachment.attachment_id} exceeds 10 MB`,
      );
    }
    const mime = (attachment.content_type ?? "application/octet-stream")
      .split(";")[0]!
      .trim()
      .toLowerCase();
    const filename = sanitizeFilename(attachment.filename ?? "attachment");
    if (mime.startsWith("image/")) {
      parts.push({
        type: "file",
        mime,
        filename,
        url: `data:${mime};base64,${bytes.toString("base64")}`,
      });
      continue;
    }
    const dir = path.join(options.workspace, ".preloop", "attachments");
    fs.mkdirSync(dir, { recursive: true });
    const id = sanitizeFilename(attachment.attachment_id ?? String(Date.now()));
    const target = path.join(dir, `${id}-${filename}`);
    fs.writeFileSync(target, bytes);
    notes.push(`Attached file (${mime}): ${target}`);
  }
  return { parts, notes };
}
