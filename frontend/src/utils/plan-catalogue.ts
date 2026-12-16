/**
 * Words for the five outcomes, their rails and the six team steps.
 *
 * Pure: no Lit, no fetch. States come from the server's evidence read; this
 * module only names steps, their needs and the one button each row offers.
 */
import type { OutcomeChoice, PlanStep, StepState } from '../console-plan-api';

export interface OutcomeCard {
  choice: OutcomeChoice;
  title: string;
  line: string;
  needs: string;
  excludes: string;
  icon: string;
  /** Initial sidebar additions in tree order. */
  reveals: string[];
}

/** Exactly the five Start cards, in order. */
export const OUTCOME_CARDS: readonly OutcomeCard[] = [
  {
    choice: 'approve',
    title: 'Approve risky tool calls',
    line: 'Put a person in front of the tool calls that matter.',
    needs: 'Needs a server, a rule, a connection.',
    excludes: 'No CLI, no model setup.',
    icon: 'shield-check',
    reveals: ['agents', 'tools', 'rules'],
  },
  {
    choice: 'review',
    title: 'Review every pull request',
    line: 'An agent reviews each pull request and posts its comments.',
    needs: 'Needs a repository, a reviewer model.',
    excludes: 'No agent install.',
    icon: 'git',
    reveals: ['flows', 'runs', 'spend'],
  },
  {
    choice: 'govern',
    title: 'See and govern the agents we already run',
    line: 'Decide which skills, plugins, servers and hooks may load.',
    needs: 'Needs the CLI on each machine, or a Claude organization.',
    excludes: 'No replacement agent or model setup.',
    icon: 'eye',
    reveals: ['agents', 'devices', 'rules', 'sessions'],
  },
  {
    choice: 'automate',
    title: 'Automate work with flows',
    line: 'Run triage, fixes or reports when an event arrives.',
    needs: 'Needs a trigger, an agent, a place to run.',
    excludes: 'Trackers and chat as flows ask for them.',
    icon: 'diagram-3',
    reveals: ['flows', 'runs'],
  },
  {
    choice: 'team',
    title: 'Roll out to a team',
    line: 'Bring people in, set up agents and flows, then check coverage and cost.',
    needs: 'Needs invites or single sign-on, and a role for each person.',
    excludes: 'Connect trackers and chat only when needed.',
    icon: 'people',
    reveals: [
      'agents',
      'people',
      'devices',
      'rules',
      'flows',
      'runs',
      'spend',
      'reports',
    ],
  },
];

export function outcomeTitle(choice: OutcomeChoice): string {
  return OUTCOME_CARDS.find((card) => card.choice === choice)?.title ?? choice;
}

export interface StepWords {
  title: string;
  need: string;
  /** The row button when the step still needs work. */
  action: string;
  href: string;
  /** The row button once evidence proves the step. */
  doneAction?: string;
}

/** Rail steps for the four single outcomes, in order per rail. */
export const RAIL_STEPS: Record<string, StepWords> = {
  server: {
    title: 'Connect a server',
    need: 'An MCP server you can sign in to.',
    action: 'Connect a server',
    href: '/console/tools',
    doneAction: 'Open tools',
  },
  rule: {
    title: 'Write a rule',
    need: 'Choose what to hold for approval.',
    action: 'Write a rule',
    href: '/console/rule-editor',
    doneAction: 'Open rules',
  },
  connect: {
    title: 'Connect an agent',
    need: 'Tools only. No model traffic.',
    action: 'Connect an agent',
    href: '/console/agents/connections',
  },
  decision: {
    title: 'First held call',
    need: 'Approve or deny it in Needs you. Then see who asked and what ran.',
    action: 'Open Needs you',
    href: '/console/inbox/approvals',
    doneAction: 'Open trace',
  },
  tracker: {
    title: 'Connect a tracker',
    need: 'GitHub, GitLab, Azure DevOps or Bitbucket, with hooks set up for you.',
    action: 'Connect a tracker',
    href: '/console/trackers',
  },
  review_flow: {
    title: 'Choose repository and reviewer',
    need: 'Repositories, a reviewer model and a trigger, with the cost per review.',
    action: 'Set up review',
    href: '/console/flows/new?setup=reviews',
    doneAction: 'Open flow',
  },
  posted: {
    title: 'First review posted',
    need: 'Happens by itself on the next pull request.',
    action: 'Open runs',
    href: '/console/flows/executions',
    doneAction: 'Open review',
  },
  discover: {
    title: 'Discover agents and devices',
    need:
      'The CLI on each machine or a Claude organization. Manual setup for ' +
      'locked machines.',
    action: 'Discover agents',
    href: '/console/agents?onboard=govern',
    doneAction: 'Open devices',
  },
  loaded: {
    title: 'Review loaded items',
    need: 'Skills, plugins, servers and hooks: installed and actually loaded.',
    action: 'Review loaded items',
    href: '/console/agents/extensions',
  },
  first_decision: {
    title: 'Make the first decision',
    need: 'Approve, deny or pin what was reported. Delivery follows.',
    action: 'Make the first decision',
    href: '/console/inbox?kind=discoveries',
    doneAction: 'Open extensions',
  },
  flow: {
    title: 'Pick a flow',
    need: 'A saved trigger, agent and place to run.',
    action: 'Pick a flow',
    href: '/console/flows/new',
    doneAction: 'Open flow',
  },
  bindings: {
    title: 'Connect what it asks for',
    need: 'Only what the flow requires.',
    action: 'Connect',
    href: '/console/trackers',
  },
  first_run: {
    title: 'First run',
    need: 'Waits for the next event.',
    action: 'Open runs',
    href: '/console/flows/executions',
    doneAction: 'Open run',
  },
};

/** The six team steps, in plan order. */
export const TEAM_STEPS: Record<string, StepWords> = {
  team: {
    title: 'Bring the team',
    need: 'Single sign-on or invites, and a role for each person.',
    action: 'Invite people',
    href: '/console/people',
    doneAction: 'People',
  },
  agents: {
    title: 'Onboard agents',
    need: 'A Claude organization or the CLI on each machine.',
    action: 'Onboard',
    href: '/console/agents?onboard=govern',
    doneAction: 'Devices',
  },
  review: {
    title: 'First flow, code review',
    need: 'A tracker and a reviewer. Connect chat only if needed.',
    action: 'Set up review',
    href: '/console/flows/new?setup=reviews',
    doneAction: 'Open review',
  },
  presets: {
    title: 'More flows from presets',
    need: 'CI triage, QA review and Metafactory.',
    action: 'Choose presets',
    href: '/console/flows',
    doneAction: 'Flows',
  },
  controls: {
    title: 'Controls',
    need: 'A rules preset, a budget and a compliance check.',
    action: 'Open controls',
    href: '/console/rules',
    doneAction: 'Open controls',
  },
  reports: {
    title: 'Reports',
    need: 'Cost per pull request and the weekly delivery report.',
    action: 'Schedule',
    href: '/console/reports',
    doneAction: 'Open report',
  },
};

export function stepWords(step: PlanStep): StepWords {
  if (step.key.startsWith('sign_in:')) {
    const provider = String(step.facts.provider ?? 'provider');
    return {
      title: `Sign in to ${provider}`,
      need: 'Calls use your own sign-in.',
      action: 'Sign in',
      href: '/console/tools',
    };
  }
  return (
    TEAM_STEPS[step.key] ??
    RAIL_STEPS[step.key] ?? {
      title: step.key,
      need: '',
      action: 'Open',
      href: '/console',
    }
  );
}

/** The one row button: label and destination, from evidence when present. */
export function stepAction(step: PlanStep): { label: string; href: string } {
  const words = stepWords(step);
  if (step.state === 'done')
    return {
      label: words.doneAction ?? words.action,
      href: step.href ?? words.href,
    };
  return { label: words.action, href: step.href ?? words.href };
}

export const STATE_LABEL: Record<StepState, string> = {
  done: 'Done',
  waiting: 'Waiting',
  needs_you: 'Needs you',
  todo: 'To do',
  unknown: 'Cannot tell yet',
  skipped: 'Skipped',
};

/** The earliest step the caller can act on; ready steps may be out of order. */
export function nextStep(steps: PlanStep[]): PlanStep | undefined {
  for (const state of ['needs_you', 'todo'] as const) {
    const found = steps.find((step) => step.state === state);
    if (found) return found;
  }
  return steps.find(
    (step) => step.state === 'waiting' || step.state === 'unknown'
  );
}

const PHRASES: Record<OutcomeChoice, RegExp> = {
  approve:
    /\b(approv\w*|risky|hold\w*|refund\w*|sign[- ]?off|block\w*|tool calls?|permission\w*)\b/i,
  review: /\b(review\w*|pull requests?|prs?|merge requests?|code review)\b/i,
  govern:
    /\b(govern\w*|discover\w*|extensions?|skills?|plugins?|hooks?|shadow|inventory|devices?|machines?)\b/i,
  automate:
    /\b(automat\w*|flows?|triage|schedul\w*|workflows?|triggers?|fix(es)? bugs?)\b/i,
  team: /\b(teams?|roll ?out|invit\w*|colleagues?|sso|single sign[- ]?on|everyone|people)\b/i,
};

/**
 * Match plain words to the five outcomes locally. No side effects and no
 * model: the person confirms any suggestion with Continue.
 */
export function matchOutcomes(text: string): OutcomeChoice[] {
  const words = text.trim();
  if (!words) return [];
  return OUTCOME_CARDS.map((card) => card.choice).filter((choice) =>
    PHRASES[choice].test(words)
  );
}
