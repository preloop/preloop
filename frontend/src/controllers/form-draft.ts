import {
  html,
  nothing,
  type ReactiveController,
  type ReactiveControllerHost,
} from 'lit';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { showToast } from '../components/confirm-dialog';
import {
  dropDraft,
  draftOwner,
  readDraft,
  sameOwner,
  trackForm,
  writeDraft,
  type DraftOwner,
} from '../services/form-drafts';

export interface FormDraftOptions<T> {
  /** The kind of form, such as `rule`. */
  kind: string;
  /**
   * The typed fields. The form counts as untouched while this returns
   * undefined, or the same fields as when `begin` was called.
   */
  read: () => T | undefined;
  /** Where the form opens again after a sign-in. */
  address?: () => string;
}

/** An outside click this soon after a step change was meant for the old step. */
const STRAY_CLICK_MS = 600;

/** Keeps what is typed into one form until it is saved or discarded. */
export class FormDraft<T extends object> implements ReactiveController {
  /** The form shows a draft from before. */
  restored = false;
  /** Something typed is in storage now. */
  kept = false;
  /** A value that looked like a secret was not kept. */
  leftOut = false;
  private target?: string;
  private owner: DraftOwner | null = null;
  private last = '';
  private untouched = '';
  private steppedAt = 0;
  private untrack?: () => void;

  constructor(
    private readonly host: ReactiveControllerHost,
    private readonly options: FormDraftOptions<T>
  ) {
    host.addController(this);
  }

  /** Start keeping this form. Returns the draft to put back, if any. */
  begin(target: string): T | undefined {
    this.stop();
    this.target = target;
    this.owner = draftOwner();
    this.untouched = this.fields();
    this.untrack = trackForm({
      address: () => this.options.address?.() ?? '',
      kept: () => this.kept,
    });
    const stored = readDraft<T>(this.options.kind, target);
    if (!stored) return undefined;
    this.restored = this.kept = true;
    this.leftOut = stored.leftOut;
    return stored.data;
  }

  /** What the form shows now came from a choice, not from typing. */
  settle(): void {
    if (this.target !== undefined) this.untouched = this.fields();
  }

  hostUpdated(): void {
    this.save();
  }

  hostDisconnected(): void {
    this.stop();
  }

  private save(): void {
    if (this.target === undefined || !sameOwner(this.owner, draftOwner()))
      return;
    const next = this.fields();
    if (next === this.last && this.kept) return;
    if (!next || next === this.untouched) {
      if (this.kept) dropDraft(this.options.kind, this.target);
      this.kept = false;
    } else
      this.kept = writeDraft(
        this.options.kind,
        this.target,
        this.options.read()
      );
    this.last = next;
  }

  private fields(): string {
    const data = this.options.read();
    return data ? JSON.stringify(data) : '';
  }

  /** The form closes. What was typed stays. */
  stop(): boolean {
    this.save();
    const kept = this.kept;
    this.release();
    return kept;
  }

  /** Escape, an outside click or the close button: keep the work and say so. */
  setAside(): void {
    if (this.stop())
      showToast(
        'Your draft is kept. Open the form again to continue.',
        'primary',
        undefined,
        true
      );
  }

  /** The form moved to another step. */
  stepped(): void {
    this.steppedAt = Date.now();
  }

  /** The second click of a double click on Continue can land outside. */
  isStray(event: Event): boolean {
    return (
      (event as CustomEvent<{ source?: string }>).detail?.source ===
        'overlay' && Date.now() - this.steppedAt < STRAY_CLICK_MS
    );
  }

  /** The work was saved, or the person chose to discard it. */
  finish(): void {
    if (this.target !== undefined) dropDraft(this.options.kind, this.target);
    this.release();
  }

  private release(): void {
    this.untrack?.();
    this.untrack = undefined;
    this.target = undefined;
    this.owner = null;
    this.last = this.untouched = '';
    this.kept = this.restored = this.leftOut = false;
  }

  /** Says that the form is not empty, and offers the empty one. */
  notice(startOver: () => void): unknown {
    if (!this.restored) return nothing;
    return html`<div
      role="status"
      data-draft-notice
      style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:var(--sl-spacing-x-small);margin-block-end:var(--sl-spacing-small);color:var(--console-muted)"
    >
      <span
        >${'Your draft is back.' + (this.leftOut ? ' Keys and secret addresses are never kept. Enter them again.' : '')}</span
      >
      <sl-button size="small" variant="text" @click=${startOver}
        >Start over</sl-button
      >
    </div>`;
  }
}
