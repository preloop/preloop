import { consoleHref } from '../console-route-aliases';
/** The person page for one account member, wherever a user is named. */
export const userHref = (id: string): string =>
  consoleHref(`/console/settings/users/${encodeURIComponent(id)}`);
