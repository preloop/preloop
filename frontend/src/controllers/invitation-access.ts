import { sameInvitationAccess } from './invitation-session';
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
    private readonly clear: () => void,
    private readonly ready: (features?: FeaturesResponse) => void
  ) {
    host.addController(this);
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
    return generation === this.generation && visibleHost(this.host);
  }

  hostConnected(): void {
    this.observer.observe(this.host);
    this.unsubscribe = onApiCachesInvalidated((reason) => {
      if (reason !== 'refresh') this.reset();
      else ++this.generation; // Invalidate reads and row actions without closing the editor.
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

  private reset(): void {
    ++this.generation;
    this.profile = undefined;
    this.clear();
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
    if (generation !== this.generation || request !== this.request) return;
    if (
      this.profile &&
      (!profile || !sameInvitationAccess(this.profile, profile))
    )
      this.reset();
    if (
      this.visible &&
      visibleHost(this.host) &&
      profile &&
      (!canInvite(profile) ||
        (this.page === 'users' &&
          !hasPermission(profile.permissions, 'view_users')) ||
        (features && !features.features?.user_management))
    ) {
      discardInviteDraft(this.page);
    }
    if (!this.visible || !visibleHost(this.host)) return;
    this.profile = profile?.enroll_only ? undefined : profile;
    this.ready(features);
    this.host.requestUpdate();
  }
}
