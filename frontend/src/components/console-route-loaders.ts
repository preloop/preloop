/** Console views register only when their route is visited. */
export const consoleRouteLoaders = {
  'console-shell': () => import('../views/authed/console-shell'),
  'oauth-consent-view': () => import('../views/authed/oauth-consent-view'),
  'dashboard-view': () =>
    import('../views/authed/dashboard-control-plane-view'),
  'briefing-view': () => import('../views/authed/briefing-view'),
  'delivery-definition-view': () =>
    import('../views/authed/delivery-definition-view'),
  'home-map': () => import('../views/authed/home-map'),
  'start-view': () => import('../views/authed/start-view'),
  'rollout-plan': () => import('../views/authed/rollout-plan'),
  'trackers-view': () => import('../views/authed/trackers-view'),
  'tracker-detail-view': () => import('../views/authed/tracker-detail-view'),
  'tracker-issue-view': () => import('../views/authed/tracker-issue-view'),
  'tool-rule-page': () => import('../views/authed/tool-rule-page'),
  'tools-view': () => import('../views/authed/tools-view'),
  'issues-view': () => import('../views/authed/issues-view'),
  'issues-compliance-view': () =>
    import('../views/authed/issues-compliance-view'),
  'issues-dependencies-view': () =>
    import('../views/authed/issues-dependencies-view'),
  'api-usage-view': () => import('../views/authed/api-usage-view'),
  'allowance-view': () => import('../views/authed/allowance-view'),
  'cost-view': () => import('../views/authed/cost-view'),
  'issue-cost-view': () => import('../views/authed/issue-cost-view'),
  'work-item-cost-view': () => import('../views/authed/work-item-cost-view'),
  'ci-identities-view': () =>
    import('../views/authed/settings/ci-identities-view'),
  'api-keys-view': () => import('../views/authed/settings/api-keys-view'),
  'api-key-view': () => import('../views/authed/settings/api-key-view'),
  'ai-models-view': () => import('../views/authed/settings/ai-models-view'),
  'ai-model-detail-view': () =>
    import('../views/authed/settings/ai-model-detail-view'),
  'my-access-view': () => import('../views/authed/settings/my-access-view'),
  'profile-view': () => import('../views/authed/settings/profile-view'),
  'security-view': () => import('../views/authed/settings/security-view'),
  'webhooks-view': () => import('../views/authed/settings/webhooks-view'),
  'flows-settings-view': () =>
    import('../views/authed/settings/flows-settings-view'),
  'appearance-view': () => import('../views/authed/settings/appearance-view'),
  'account-view': () => import('../views/authed/settings/account-view'),
  'plan-view': () => import('../views/authed/settings/plan-view'),
  'records-view': () => import('../views/authed/settings/records-view'),
  'compliance-view': () => import('../views/authed/settings/compliance-view'),
  'extension-detail-view': () =>
    import('../views/authed/settings/extension-detail-view'),
  'compliance-device-view': () =>
    import('../views/authed/settings/compliance-device-view'),
  'emergency-view': () => import('../views/authed/settings/emergency-view'),
  'claude-organization-view': () =>
    import('../views/authed/settings/claude-organization-view'),
  'subscriptions-view': () =>
    import('../views/authed/settings/subscriptions-view'),
  'classic-roles-view': () => import('../views/authed/settings/roles-view'),
  'user-management-view': () =>
    import('../views/authed/settings/user-management-view'),
  'user-detail-view': () => import('../views/authed/settings/user-detail-view'),
  'members-view': () => import('../views/authed/members-view'),
  'roles-view': () => import('../views/authed/roles-view'),
  'team-management-view': () =>
    import('../views/authed/settings/team-management-view'),
  'invitation-management-view': () =>
    import('../views/authed/settings/invitation-management-view'),
  'notification-preferences-view': () =>
    import('../views/authed/notification-preferences-view'),
  'flow-proposals-view': () => import('../views/authed/flow-proposals-view'),
  'flows-view': () => import('../views/authed/flows-view'),
  'runners-view': () => import('../views/authed/runners-view'),
  'flow-view': () => import('../views/authed/flow-view'),
  'flow-executions-view': () => import('../views/authed/flow-executions-view'),
  'flow-execution-view': () => import('../views/authed/flow-execution-view'),
  'agent-conversations-view': () => import('./builtin-agent-settings'),
  'agent-sessions-view': () => import('../views/authed/agent-sessions-view'),
  'runtime-sessions-view': () =>
    import('../views/authed/runtime-sessions-view'),
  'worker-results-view': () => import('../views/authed/worker-results-view'),
  'artifacts-view': () => import('../views/authed/artifacts-view'),
  'delivery-reports-view': () =>
    import('../views/authed/delivery-reports-view'),
  'delivery-report-view': () => import('../views/authed/delivery-report-view'),
  'approval-view': () => import('../views/authed/approval-view'),
  'approvals-view': () => import('../views/authed/approvals-view'),
  'policies-view': () => import('../views/authed/policies-view'),
  'code-flow-view': () => import('../views/authed/code-flow-view'),
  'code-executions-view': () => import('../views/authed/code-executions-view'),
  'audit-view': () => import('../views/authed/audit-view'),
  'agents-view': () => import('../views/authed/agents-view'),
  'agent-detail-view': () => import('../views/authed/agent-detail-view'),
  'agent-talk-view': () => import('../views/authed/agent-talk-view'),
  'session-case-view': () => import('../views/authed/session-case-view'),
  'attention-view': () => import('../views/authed/attention-view'),
  'inbox-view': () => import('../views/authed/inbox-view'),
};
