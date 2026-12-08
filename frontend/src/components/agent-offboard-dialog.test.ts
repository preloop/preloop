import { expect, waitUntil } from '@open-wc/testing';
import { confirmOffboardPlan } from './agent-offboard-dialog';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import type { OffboardFlowPlan } from '../types';

const plan: OffboardFlowPlan = {
  flows: [
    {
      id: 'flow',
      name: 'Scheduled review',
      is_enabled: true,
      uses_model: true,
      uses_agent: true,
    },
  ],
  models: [{ id: 'replacement-model', name: 'Team model' }],
  agents: [{ id: 'replacement-agent', name: 'Workstation' }],
  hidden_flows: 0,
  can_edit: true,
  handback_pending: false,
};

describe('agent offboard dialog', () => {
  for (const action of ['cancel', 'keep', 'disable', 'retarget']) {
    it(`applies the ${action} choice`, async () => {
      const result = confirmOffboardPlan('Example workstation', plan);
      const root = document.querySelector('confirm-dialog')!.shadowRoot!;
      await waitUntil(() => root.querySelector('sl-dialog[open]'));
      const select = root.querySelector('sl-select') as HTMLSelectElement;
      if (action === 'retarget' || action === 'disable') {
        select.value = action;
        select.dispatchEvent(new CustomEvent('sl-change'));
      }
      expect(await answerConfirmDialog(action !== 'cancel')).to.contain(
        'Scheduled review'
      );
      const payload = await result;
      if (action === 'cancel') expect(payload).to.equal(null);
      else if (action === 'keep')
        expect(payload).to.deep.equal({ lifecycle_action: 'decommission' });
      else {
        expect(payload?.offboard_flows?.action).to.equal(action);
        expect(payload?.offboard_flows?.flow_ids).to.deep.equal(['flow']);
        if (action === 'retarget') {
          expect(payload?.offboard_flows?.agent_id).to.equal(
            'replacement-agent'
          );
          expect(payload?.offboard_flows?.model_id).to.equal(
            'replacement-model'
          );
        }
      }
    });
  }
});
