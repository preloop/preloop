/**
 * Where a run goes when it does not use a private runner.
 *
 * Preloop Cloud runs it on Preloop's servers. Every other edition runs it on
 * the customer's own server, so the console must not call that "hosted".
 *
 * `getFeatures()` records the edition here, so plain functions can word a
 * sentence without a request of their own. Until it has answered, the words
 * are Cloud's.
 */
let installation = false;

/** Record the edition the server reported. An older server is not Cloud. */
export function noteEdition(edition: string | null | undefined): void {
  installation = edition !== 'cloud';
}

/** Forget the edition. For tests. */
export function resetRunLocation(): void {
  installation = false;
}

/** True when runs without a private runner stay on the customer's server. */
export function runsOnThisInstallation(): boolean {
  return installation;
}

/** Name of that place, as a label. */
export function hostedPlace(): string {
  return installation ? 'This installation' : 'Preloop hosted';
}
