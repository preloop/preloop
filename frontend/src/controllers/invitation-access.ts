import { sameMembership, sameInvitationAccess } from './invitation-session';
import type { LitElement, ReactiveController } from 'lit';
import {
  getFeatures,
  getUserProfile,
  hasPermission,
  onApiCachesInvalidated,
  type FeaturesResponse,
  type UserProfile,
} from '../api';
import {
  activeInviteHost,
  canInvite,
  discardInviteDraft,
  type InvitePage,
} from '../components/invitation-checkout';

/** A routed page can remain connected while the shell withholds its slot. */
export function visibleHost(host: HTMLElement): boolean {
  return activeInviteHost(host);
}

/** Keep directory requests and edit controls on the same verified profile. */
export class InvitationAccess implements ReactiveController {
  private profile?: UserProfile;
  private previous?: UserProfile;
  private session: string | null = null;
  private unsubscribe?: () => void;
  private visible = false;
  private readonly observer = new ResizeObserver(() => {
    if (this.host.isConnected && this.visible !== visibleHost(this.host)) {
      this.reset();
      void this.load();
    }
  });
  generation = 0;
  private request = 0;

  constructor(
    private readonly host: LitElement,
    private readonly page: InvitePage,
    private readonly clear: (keepEditor: boolean) => void,
    private readonly ready: (features?: FeaturesResponse) => void
  ) {
    host.addController(this);
  }

  // Only the editor may stay mounted. Row actions and directory reads
  // have no authority until the new profile and features have resolved.
  get keepEditor(): boolean {
    return (
      !!this.previous && canInvite(this.previous, this.previous, this.page)
    );
  }

  get loaded(): boolean {
    return !!this.profile;
  }

  allows(permission: string): boolean {
    return (
      !!this.profile && hasPermission(this.profile.permissions, permission)
    );
  }

  async mayChangeInvitation(generation: number): Promise<boolean> {
    const profile = await getUserProfile();
    if (!this.current(generation) || !this.profile) return false;
    if (
      canInvite(profile, this.profile) &&
      hasPermission(profile.permissions, 'view_users')
    )
      return true;
    this.reset();
    void this.load();
    return false;
  }

  inAccount(row: { account_id?: string }): boolean {
    return !row.account_id || row.account_id === this.profile?.account_id;
  }

  current(generation: number): boolean {
    return (
      generation === this.generation &&
      this.session === localStorage.getItem('accessToken') &&
      visibleHost(this.host)
    );
  }

  hostConnected(): void {
    this.observer.observe(this.host);
    this.session = localStorage.getItem('accessToken');
    this.unsubscribe = onApiCachesInvalidated((reason) => {
      this.session = localStorage.getItem('accessToken');
      this.reset(
        reason === 'refresh' && !!this.session && visibleHost(this.host)
      );
      const generation = this.generation;
      // The API drops its cached profile after notifying reset hooks.
      queueMicrotask(() => {
        if (
          generation === this.generation &&
          localStorage.getItem('accessToken')
        )
          void this.load();
      });
    });
    void this.load();
  }

  hostDisconnected(): void {
    this.observer.disconnect();
    this.unsubscribe?.();
    this.reset();
  }

  reload(): void {
    this.reset();
    void this.load();
  }

  private reset(renewing = false): void {
    ++this.generation;
    this.previous = renewing ? (this.profile ?? this.previous) : undefined;
    this.profile = undefined;
    this.clear(this.keepEditor);
    this.host.requestUpdate();
  }

  private async load(): Promise<void> {
    this.visible = visibleHost(this.host);
    const generation = this.generation;
    const request = ++this.request;
    const [profile, features] = await Promise.all([
      getUserProfile().catch(() => undefined),
      getFeatures().catch(() => undefined),
    ]);
    if (!this.current(generation) || request !== this.request) return;
    const previous = this.previous ?? this.profile;
    this.previous = undefined;
    if (
      previous &&
      (!profile ||
        !sameMembership(previous, profile) ||
        !features?.features ||
        (canInvite(previous, previous, this.page) &&
          !sameInvitationAccess(previous, profile)))
    ) {
      if (profile && !sameInvitationAccess(previous, profile))
        discardInviteDraft(this.page);
      this.profile = undefined;
      this.clear(false);
      this.ready();
      this.host.requestUpdate();
      return;
    }
    if (!this.visible) return;
    if (
      profile &&
      (!canInvite(profile, profile, this.page) ||
        (features && !features.features?.user_management))
    ) {
      discardInviteDraft(this.page);
      if (previous) this.clear(false);
    }
    this.profile = profile?.enroll_only ? undefined : profile;
    this.ready(features);
    this.host.requestUpdate();
  }
}
