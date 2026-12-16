/**
 * Connects Inbox's Pin view to the personal pin store. Loaded with the Inbox
 * route so Home does not pull in the Inbox page to show its pins.
 */
import { isPinned, pinId, pinView, unpinView } from '../console-pins';
import {
  registerInboxPinCheck,
  registerInboxPinHandler,
} from '../views/authed/inbox-view';

/**
 * Register the pin handler and check. Pinning a selection that is already
 * pinned removes it, so the one control reads Pin view or Unpin view.
 */
export function connectInboxPins(): void {
  registerInboxPinCheck((filters) => isPinned('inbox', filters));
  registerInboxPinHandler(({ name, filters }) => {
    if (isPinned('inbox', filters)) unpinView(pinId('inbox', filters));
    else pinView({ list: 'inbox', name, filters });
  });
}
connectInboxPins();
