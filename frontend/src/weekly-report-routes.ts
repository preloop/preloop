import type { Route, RouteAction } from './router';

const reportViews = new Set([
  'cost-view',
  'approvals-view',
  'attention-view',
  'governance-view',
]);

/** A weekly report link names its account and window. */
export function isReportLink(params: URLSearchParams): boolean {
  return ['account_id', 'start_date', 'end_date'].some((key) =>
    params.has(key)
  );
}

/** Mount report lists before ordinary page construction or data subscriptions. */
export function withWeeklyReportRoutes(routes: readonly Route[]): Route[] {
  return routes.map((route) => {
    const previousAction = route.action;
    const action: RouteAction = async function (
      this: Route,
      context,
      commands
    ) {
      const result = await previousAction?.call(this, context, commands);
      if (result != null) return result;
      const params = new URLSearchParams(context.search);
      // The unified Inbox filters by `kind` on its own addresses. A report
      // link always names its window, so only those stay report lists there.
      const inbox = /^\/console\/inbox(\/approvals)?\/?$/.test(
        context.pathname
      );
      if (params.has('kind') && (!inbox || isReportLink(params))) {
        await import('./components/weekly-report-list');
        return commands.component('weekly-report-list');
      }
      return result;
    };
    return {
      ...route,
      ...(route.children
        ? { children: withWeeklyReportRoutes(route.children) }
        : {}),
      ...(reportViews.has(route.component ?? '') ? { action } : {}),
    };
  });
}
