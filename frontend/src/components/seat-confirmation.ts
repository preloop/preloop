import './confirm-dialog';

// Classic can submit several addresses together. Separate the decisions so
// opening one review never dismisses another or authorizes a whole batch.
let previous = Promise.resolve();

export function confirmSeat(
  email: string,
  message: string,
  current: () => boolean = () => true,
  confirmLabel = 'Approve and invite',
  signal?: AbortSignal
): Promise<boolean> {
  const decision = previous.then(async () => {
    if (!current()) return false;
    const dialog = document.createElement('confirm-dialog');
    document.body.append(dialog);
    const controller = new AbortController();
    const abort = () => controller.abort();
    window.addEventListener('auth-change', abort);
    signal?.addEventListener('abort', abort);
    try {
      return await dialog.ask({
        title: 'Add a paid seat?',
        message,
        detail: email,
        confirmLabel,
        variant: 'primary',
        consoleForm: true,
        signal: controller.signal,
      });
    } finally {
      window.removeEventListener('auth-change', abort);
      signal?.removeEventListener('abort', abort);
      dialog.remove();
    }
  });
  previous = decision.then(
    () => undefined,
    () => undefined
  );
  return decision;
}
