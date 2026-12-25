import type { ReactiveController, ReactiveControllerHost } from 'lit';
import {
  getCurrentContents,
  type CurrentContent,
  type ExtensionKey,
} from '../extension-inventory-api';
import { formatRelativeTime } from './date';

export type ContentsByHash = ReadonlyMap<string, CurrentContent>;
type Key = Pick<ExtensionKey, 'agent_kind' | 'extension_kind' | 'extension_id'>;

/** "Version 1.4.0 · 3 devices · last reported 2 hours ago". */
export function contentFacts(content?: CurrentContent): string {
  if (!content) return '';
  const { versions, device_count: count, device } = content;
  return [
    versions.length ? `Version ${versions.join(', ')}` : 'No version reported',
    device
      ? `Device ${device}`
      : `${count} ${count === 1 ? 'device' : 'devices'}`,
    `last reported ${formatRelativeTime(content.last_seen_at)}`,
  ].join(' · ');
}

/**
 * What a person can check about each hash of the extension on screen.
 *
 * The facts only explain: a failed read leaves the hashes, which still work.
 */
export class ExtensionContentFacts implements ReactiveController {
  private key = '';
  /** A new map after each read, so a child given it draws again. */
  contents: ContentsByHash = new Map();

  constructor(private readonly host: ReactiveControllerHost) {
    host.addController(this);
  }

  hostDisconnected(): void {
    this.key = '';
    this.contents = new Map();
  }

  /** Read once for each extension shown. */
  show(extension?: Key): void {
    const key = extension
      ? JSON.stringify([
          extension.agent_kind,
          extension.extension_kind,
          extension.extension_id,
        ])
      : '';
    if (key === this.key) return;
    this.key = key;
    this.contents = new Map();
    if (!extension) return;
    void getCurrentContents(extension)
      .then((rows) => {
        if (this.key !== key) return;
        this.contents = new Map(rows.map((row) => [row.content_hash, row]));
        this.host.requestUpdate();
      })
      .catch(() => undefined);
  }

  of(hash: string): string {
    return contentFacts(this.contents.get(hash));
  }
}
