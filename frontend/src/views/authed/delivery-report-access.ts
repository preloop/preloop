import {
  getUserProfile,
  hasConsoleIdentity,
  onApiCachesInvalidated,
} from '../../api';
import { ReportsPage } from './reports-page';
import { currentConsoleSession } from '../../console-session';
import { hasPermission, type UserPermissions } from '../../permissions';
import {
  preparedConsoleFrame,
  subscribeConsolePreferences,
} from '../../utils/console-preferences';

/** Classic may have a verified profile without a preference cache. */
export class ClassicReportAccess {
  private readonly session = currentConsoleSession();
  private permissions: UserPermissions;
  private generation = 0;
  private expired = false;
  private readonly detach: () => void;

  constructor(clear: () => void) {
    const expire = () => {
      this.disconnect();
      clear();
    };
    const scope = this.session?.cache.onDispose(expire);
    const frame = subscribeConsolePreferences((change) => {
      if (change === 'reset') expire();
    });
    const auth = onApiCachesInvalidated((reason) => {
      if (reason !== 'refresh') expire();
    });
    this.detach = () => {
      scope?.();
      frame();
      auth();
    };
  }

  disconnect(): void {
    this.expired = true;
    this.detach();
  }

  get current(): boolean {
    return !this.expired && currentConsoleSession() === this.session;
  }

  can(permission: string): boolean {
    const permissions = this.session
      ? this.session.permissions
      : this.permissions;
    return (
      this.current &&
      (permissions === null || Array.isArray(permissions)) &&
      hasPermission(permissions, permission)
    );
  }

  /** Ignore older answers even when the transport cannot cancel them. */
  begin(): () => boolean {
    const generation = ++this.generation;
    return () => this.current && generation === this.generation;
  }

  async resolve(current: () => boolean): Promise<void> {
    if (this.session) return;
    this.permissions = undefined;
    const frame = preparedConsoleFrame();
    const profile = frame ? frame.profile : await getUserProfile();
    if (current())
      this.permissions =
        hasConsoleIdentity(profile) && !profile.enroll_only
          ? profile.permissions
          : undefined;
  }
}

export interface ReportPrices {
  cost_withheld?: boolean;
  cost_usd?: number | null;
}

export abstract class DeliveryPage<
  T extends ReportPrices & { id: string },
  D,
> extends ReportsPage<T, D> {
  get readable(): boolean {
    return (
      this.active &&
      currentConsoleSession() === this.session &&
      (this.session.permissions === null ||
        Array.isArray(this.session.permissions)) &&
      this.can('view_flows')
    );
  }

  protected get pageConfirmed(): boolean {
    const pager = this.list?.pager;
    return (
      this.filterTimer === undefined &&
      !!pager?.ready &&
      !pager.loading &&
      !pager.pageFailed
    );
  }

  protected get pageWithheld(): boolean {
    return !!this.list?.pager?.pages.some(
      (page) => 'cost_withheld' in page && page.cost_withheld === true
    );
  }

  protected get pageGranted(): boolean {
    return !!this.list?.pager?.pages.every(
      (page) => 'cost_withheld' in page && page.cost_withheld === false
    );
  }

  protected get mayReadCost(): boolean {
    return this.readable && this.can('view_cost') && !this.pageWithheld;
  }
}
