/**
 * Public views that register only when their route is visited.
 *
 * The landing page, the SSR static wrappers and the login view stay in the
 * entry bundle: they are what a cold `/`, a prerendered page or a self-hosted
 * redirect to `/login` paints first. Everything else here is a page most
 * visitors, and every console deep link, never render.
 */
export const publicRouteLoaders = {
  'register-view': () => import('../views/public/register-view'),
  'forgot-password-view': () => import('../views/public/forgot-password-view'),
  'reset-password-view': () => import('../views/public/reset-password-view'),
  'verify-email-view': () => import('../views/public/verify-email-view'),
  'request-demo-view': () => import('../views/public/request-demo-view'),
  'delete-account-view': () => import('../views/public/delete-account-view'),
  'delete-account-confirm-view': () =>
    import('../views/public/delete-account-confirm-view'),
  'public-pricing-view': () => import('../views/public/pricing-view'),
  'welcome-view': () => import('../views/public/welcome-view'),
  'not-found-view': () => import('../views/public/not-found-view'),
} satisfies Record<string, () => Promise<unknown>>;
