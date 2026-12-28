/**
 * Every place the Preloop agent may send a person, owned by the console.
 *
 * The server knows the same list without the routes. It is generated from
 * this file into `backend/preloop/catalog/destinations.yaml` by
 * `scripts/build-destinations.mjs`, and a test fails when the two differ.
 * The server sends an id; only the console turns an id into a route.
 *
 * Keep this module free of imports: the script reads it on its own.
 */

export type FieldType =
  'text' | 'multiline' | 'choice' | 'email' | 'amount' | 'page' | 'condition';

/** What a field may choose from, by the list the server looks in. */
export type PickKind = 'preset' | 'tracker' | 'repository' | 'budget' | 'tool';

export interface DestinationField {
  /** What the person reads beside the value. */
  label: string;
  type: FieldType;
  /** The longest value, in characters. */
  max?: number;
  /**
   * Allowed values of a choice, with the words shown for each. For a
   * condition: the comparisons, as the rule editor words them.
   */
  choices?: Readonly<Record<string, string>>;
  /** Filled only when the person typed this exact value themselves. */
  typed?: true;
  /**
   * The value names one object that exists. The server finds it among those
   * this person may see and sends its id. The console puts that id, and
   * nothing else, into its own route under this query parameter, so the page
   * opens with the object chosen.
   */
  pick?: { kind: PickKind; param: string };
  /** The form has nothing to open without this value. */
  required?: true;
  /**
   * The form cannot be saved without this value, or its default is wide.
   * While the draft has none, the card names it with these words.
   */
  left?: string;
}

export interface DestinationSpec {
  /** Words on the button. */
  label: string;
  /** The console route. Only checked ids of `pick` fields are added to it. */
  href: string;
  /** Every permission this person needs. */
  permissions: readonly string[];
  /** The feature the installation or plan needs, if any. */
  feature?: string;
  /** Present for a form: the form id the shell opens. */
  form?: string;
  /** The curated action the shell checks again before it opens the form. */
  action?: string;
  /** What the agent may fill. A secret is never in this list. */
  fields: Readonly<Record<string, DestinationField>>;
  /** What stays empty for the person, in plain words. */
  never?: string;
  /**
   * The button that leads on when the form opens, and the one that saves, as
   * the form itself names them. Absent where they depend on what is chosen.
   */
  next?: string;
  last?: string;
  /** How many steps the form counts, when it counts them. */
  steps?: number;
  /** The server record that means "done". Absent for a page. */
  done?: string;
}

const NAME: DestinationField = { label: 'Name', type: 'text', max: 100 };

const TRACKER: DestinationField = {
  label: 'Tracker',
  type: 'text',
  max: 100,
  pick: { kind: 'tracker', param: 'trackerId' },
};

const REPOSITORY: DestinationField = {
  label: 'Repository',
  type: 'text',
  max: 255,
  pick: { kind: 'repository', param: 'project' },
};

const LIMIT: DestinationField = {
  label: 'Limit in USD',
  type: 'amount',
  max: 14,
  typed: true,
};

const WARN: DestinationField = {
  label: 'Warn at, in USD',
  type: 'amount',
  max: 14,
  typed: true,
};

/** The comparisons of the rule editor (`operatorWords`). */
const COMPARISONS = {
  empty: 'is empty',
  '==': 'is',
  '!=': 'is not',
  '>': 'is over',
  '>=': 'is at least',
  '<': 'is under',
  '<=': 'is at most',
  startsWith: 'starts with',
  contains: 'contains',
  endsWith: 'ends with',
  in: 'is one of',
  matches: 'matches regex',
  glob: 'matches path pattern',
} as const;

const TRACKER_PROVIDERS = {
  github: 'GitHub',
  gitlab: 'GitLab',
  jira: 'Jira',
  bitbucket: 'Bitbucket Cloud',
  bitbucket_dc: 'Bitbucket Data Center',
  azure_devops: 'Azure DevOps',
} as const;

const DEFINED = {
  'page.home': {
    label: 'Home',
    href: '/console',
    permissions: [],
    fields: {},
  },
  'page.inbox': {
    label: 'Inbox',
    href: '/console/inbox',
    permissions: [],
    fields: {},
  },
  'page.approvals': {
    label: 'Approvals',
    href: '/console/inbox/approvals',
    permissions: ['view_approvals'],
    fields: {},
  },
  'page.sessions': {
    label: 'Sessions',
    href: '/console/sessions',
    permissions: [],
    fields: {},
  },
  'page.audit': {
    label: 'Audit log',
    href: '/console/audit',
    permissions: ['view_audit_logs'],
    fields: {},
  },
  'page.agents': {
    label: 'Agents',
    href: '/console/agents',
    permissions: ['view_agents'],
    fields: {},
  },
  'page.flows': {
    label: 'Flows',
    href: '/console/flows',
    permissions: ['view_flows'],
    fields: {},
  },
  'page.rules': {
    label: 'Rules',
    href: '/console/rules',
    permissions: ['view_policies'],
    feature: 'policies_console',
    fields: {},
  },
  'page.models': {
    label: 'Models',
    href: '/console/models',
    permissions: ['view_ai_models'],
    fields: {},
  },
  'page.tools': {
    label: 'Tools',
    href: '/console/tools',
    permissions: ['view_mcp_servers'],
    fields: {},
  },
  'page.people': {
    label: 'People',
    href: '/console/people',
    permissions: ['view_users'],
    fields: {},
  },
  'page.trackers': {
    label: 'Trackers',
    href: '/console/flows/trackers',
    permissions: ['view_trackers'],
    fields: {},
  },
  'page.runners': {
    label: 'Runners',
    href: '/console/flows/runners',
    permissions: ['view_flows'],
    fields: {},
  },
  'page.spend': {
    label: 'Spend',
    href: '/console/spend',
    permissions: ['view_cost'],
    fields: {},
  },
  'page.budgets': {
    label: 'Budgets',
    href: '/console/spend/budgets',
    permissions: ['view_cost'],
    fields: {},
  },
  'page.settings.account': {
    label: 'Account settings',
    href: '/console/settings/account',
    permissions: ['manage_account'],
    fields: {},
  },
  'page.settings.plan': {
    label: 'Plan',
    href: '/console/settings/account/plan',
    permissions: ['manage_account'],
    feature: 'billing',
    fields: {},
  },
  'page.settings.keys': {
    label: 'API keys',
    href: '/console/settings/integrations/api-keys',
    permissions: [],
    fields: {},
  },
  'page.settings.webhooks': {
    label: 'Webhooks',
    href: '/console/settings/integrations/webhooks',
    permissions: ['view_policies'],
    fields: {},
  },
  'page.settings.chat': {
    label: 'Chat connections',
    href: '/console/settings/integrations/chat',
    permissions: [],
    feature: 'chat_connections',
    fields: {},
  },
  'page.settings.profile': {
    label: 'Your profile',
    href: '/console/settings/personal/profile',
    permissions: [],
    fields: {},
  },
  'page.settings.access': {
    label: 'Your access',
    href: '/console/settings/personal/access',
    permissions: [],
    fields: {},
  },
  'page.settings.security': {
    label: 'Your security settings',
    href: '/console/settings/personal/security',
    permissions: [],
    fields: {},
  },
  'page.settings.appearance': {
    label: 'Appearance',
    href: '/console/settings/personal/appearance',
    permissions: [],
    fields: {},
  },
  'page.settings.notifications': {
    label: 'Notifications',
    href: '/console/settings/personal/notifications',
    permissions: [],
    fields: {},
  },
  'page.documentation': {
    label: 'Documentation page',
    // Opened on the documentation site, from the console's own index.
    href: '',
    permissions: [],
    fields: { page: { label: 'Page', type: 'page', max: 120 } },
  },
  'draft.tracker.connect': {
    label: 'Add tracker',
    href: '/console/flows/trackers',
    permissions: ['view_trackers', 'create_trackers'],
    form: 'tracker.connect',
    action: 'tracker.connect',
    fields: {
      provider: {
        label: 'Provider',
        type: 'choice',
        choices: TRACKER_PROVIDERS,
      },
      name: NAME,
    },
    never: 'the token and the server address',
    next: 'Continue',
    last: 'Connect tracker',
    steps: 4,
    done: 'tracker.created',
  },
  'draft.github.connect': {
    label: 'Add tracker, with GitHub selected',
    href: '/console/flows/trackers',
    permissions: ['view_trackers', 'create_trackers'],
    feature: 'github_app',
    form: 'github.connect',
    action: 'tracker.connect',
    fields: {},
    never: 'everything on GitHub’s side',
    done: 'github.attached',
  },
  'draft.person.invite': {
    label: 'Invite a person',
    href: '/console/people/invitations',
    permissions: ['invite_users'],
    form: 'person.invite',
    action: 'person.invite',
    fields: {
      email: {
        label: 'Email',
        type: 'email',
        max: 254,
        typed: true,
        left: 'the email address',
      },
    },
    never: 'the role',
    next: 'Continue',
    last: 'Send invite',
    steps: 4,
    done: 'invitation.created',
  },
  'draft.review.setup': {
    label: 'Set up review',
    href: '/console/flows/new?setup=reviews',
    permissions: [
      'create_flows',
      'view_flows',
      'view_trackers',
      'view_organizations',
      'view_projects',
      'view_ai_models',
    ],
    form: 'review.setup',
    action: 'flow.create',
    fields: {
      tracker: TRACKER,
      repository: { ...REPOSITORY, left: 'the repositories' },
      trigger: {
        label: 'Review',
        type: 'choice',
        choices: { opened: 'New pull requests', updates: 'Every update' },
      },
    },
    never: 'the reviewer’s model and your OK for posting reviews',
    next: 'Continue',
    last: 'Enable reviews',
    steps: 4,
    done: 'flow.created',
  },
  'draft.flow.create': {
    label: 'New flow',
    href: '/console/flows/new',
    permissions: ['view_flows', 'create_flows'],
    form: 'flow.create',
    action: 'flow.create',
    fields: {
      preset: {
        label: 'Preset',
        type: 'text',
        max: 100,
        pick: { kind: 'preset', param: 'preset_id' },
      },
      name: NAME,
      trigger: {
        label: 'Trigger',
        type: 'choice',
        choices: {
          manual: 'Manual',
          tracker: 'Tracker event',
          schedule: 'Schedule',
          webhook: 'Webhook',
          flow: 'Flow result',
          chat: 'Chat',
        },
      },
      tracker: TRACKER,
      repository: REPOSITORY,
      prompt: { label: 'Prompt', type: 'multiline', max: 4000 },
    },
    never: 'credentials and limits',
    next: 'Continue',
    last: 'Create flow',
    steps: 4,
    done: 'flow.created',
  },
  'draft.model.add': {
    label: 'Add a model',
    href: '/console/models',
    permissions: ['view_ai_models', 'create_ai_models'],
    form: 'model.add',
    action: 'model.create',
    fields: {
      provider: { label: 'Provider', type: 'text', max: 60 },
      model: {
        label: 'Model identifier',
        type: 'text',
        max: 200,
        left: 'the model',
      },
      name: NAME,
    },
    never: 'the key and the endpoint address',
    next: 'Next',
    last: 'Add model',
    steps: 4,
    done: 'model.created',
  },
  'draft.server.connect': {
    label: 'Connect a server',
    href: '/console/tools',
    permissions: ['view_mcp_servers', 'create_mcp_servers'],
    form: 'server.connect',
    action: 'server.connect',
    fields: { name: NAME },
    never: 'the address and the credential',
    done: 'server.created',
  },
  'draft.agent.add': {
    label: 'Add an agent',
    href: '/console/agents',
    permissions: ['view_agents', 'manage_own_agents'],
    form: 'agent.add',
    action: 'agent.create',
    fields: { name: NAME },
    never: 'the enrolment secret',
    next: 'Continue',
    last: 'Create agent and key',
    steps: 4,
    done: 'agent.created',
  },
  'draft.key.issue': {
    label: 'Create an API key',
    href: '/console/settings/integrations/api-keys',
    permissions: [],
    form: 'key.issue',
    fields: {
      name: NAME,
      expiry: {
        label: 'Expires',
        type: 'choice',
        choices: {
          '7days': '7 days',
          '30days': '30 days',
          '90days': '90 days',
        },
      },
    },
    never: 'the key itself and its scopes',
    next: 'Review access',
    last: 'Create API key',
    done: 'key.created',
  },
  'draft.budget.set': {
    label: 'Set a budget',
    href: '/console/spend/budgets',
    permissions: ['view_cost', 'manage_budgets'],
    form: 'budget.set',
    fields: {
      applies_to: {
        label: 'Applies to',
        type: 'choice',
        choices: {
          account: 'The account',
          managed_agent: 'One agent',
          user: 'One person',
          team: 'One team',
          ai_model: 'One model',
        },
      },
      limit_usd: { ...LIMIT, left: 'the limit' },
      warn_usd: WARN,
    },
    never: 'the period and the effect',
    next: 'Review',
    last: 'Set a budget',
    done: 'budget.saved',
  },
  'draft.budget.edit': {
    label: 'Edit a budget',
    href: '/console/spend/budgets?dialog=set',
    permissions: ['view_cost', 'manage_budgets'],
    form: 'budget.edit',
    fields: {
      budget: {
        label: 'Budget',
        type: 'text',
        max: 200,
        pick: { kind: 'budget', param: 'policy' },
        required: true,
      },
      limit_usd: LIMIT,
      warn_usd: WARN,
    },
    never: 'the review and the save',
    next: 'Review',
    last: 'Edit budget',
    done: 'budget.saved',
  },
  'draft.rule.create': {
    label: 'Write a rule',
    href: '/console/rules/edit',
    permissions: [
      'view_policies',
      'manage_policies',
      'manage_tools',
      'view_approvals',
    ],
    feature: 'policies_console',
    form: 'rule.create',
    action: 'rule.create',
    fields: {
      tool: {
        label: 'Tool',
        type: 'text',
        max: 300,
        pick: { kind: 'tool', param: 'tool' },
        left: 'the tool',
      },
      condition: {
        label: 'When',
        type: 'condition',
        max: 300,
        choices: COMPARISONS,
        left: 'when it applies',
      },
      not_covered: { label: 'Not in this draft', type: 'text', max: 200 },
      description: { label: 'Rule name', type: 'text', max: 300 },
    },
    never: 'the approvers',
    next: 'Review rule',
    last: 'Save rule',
    done: 'rule.created',
  },
  'draft.classifier.add': {
    label: 'Add a classifier',
    href: '/console/rules/sensitive-data',
    permissions: ['view_policies', 'manage_policies'],
    feature: 'policies_console',
    form: 'classifier.add',
    fields: {},
    never: 'the model, the policy text and the categories',
    done: 'classifier.saved',
  },
  'draft.rule.model': {
    label: 'Write a rule for model requests',
    // The editor for model rules opens on "When", with the classifier chosen.
    href: '/console/rules/edit?editor=advanced&detector=classifier&step=when',
    permissions: ['view_policies', 'manage_policies'],
    feature: 'policies_console',
    form: 'rule.model',
    action: 'rule.create',
    fields: {},
    never: 'the classifier and the decision',
    next: 'Continue',
    last: 'Save rule',
    steps: 4,
    done: 'model_rule.created',
  },
  'draft.chat.connect': {
    label: 'Connect chat',
    href: '/console/settings/integrations/chat',
    permissions: ['manage_policies'],
    feature: 'chat_connections',
    form: 'chat.connect',
    fields: {
      provider: {
        label: 'Provider',
        type: 'choice',
        choices: {
          slack: 'Slack',
          mattermost: 'Mattermost',
          discord: 'Discord',
          teams: 'Microsoft Teams',
        },
      },
    },
    never: 'the workspace sign-in',
    done: 'chat.connected',
  },
  'draft.emergency.stop': {
    label: 'Emergency stop',
    href: '/console/emergency',
    permissions: ['manage_kill_switch'],
    form: 'emergency.stop',
    fields: {},
    never: 'the reason and the scope',
    done: 'stop.activated',
  },
} as const satisfies Record<string, DestinationSpec>;

export type Destination = keyof typeof DEFINED;

export const DESTINATIONS: Readonly<Record<Destination, DestinationSpec>> =
  DEFINED;

/** The destination, if the console has one with this exact id. */
export function destinationFor(id: unknown): DestinationSpec | null {
  return typeof id === 'string' &&
    Object.prototype.hasOwnProperty.call(DESTINATIONS, id)
    ? DESTINATIONS[id as Destination]
    : null;
}
