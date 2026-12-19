import { expect } from '@open-wc/testing';
import { render } from 'lit';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../../console-read-cache';
import { setConsoleSession } from '../../../console-session';
import type { AIModel } from '../../../types';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../../utils/console-preferences';
import { AIModelDetailView } from './ai-model-detail-view';

for (const redesigned of [false, true]) {
  describe(`Gateway routing in ${redesigned ? 'New' : 'Classic'} model detail`, () => {
    let view: AIModelDetailView;
    let model: AIModel;
    let transport: sinon.SinonStub;
    let reload: sinon.SinonStub;

    beforeEach(() => {
      // Keep the detail detached so no profile, usage or provider reads run.
      sinon
        .stub(Storage.prototype, 'getItem')
        .withArgs('accessToken')
        .returns('inert');
      transport = sinon.stub(window, 'fetch');
      setNewConsoleForTest(redesigned);
      setConsoleSession({
        enabled: redesigned,
        permissions: ['edit_ai_models'],
        cache: new ConsoleReadCache({
          person: 'reader',
          effectivePerson: 'reader',
          account: 'account',
          scope: 'own',
          accessRevision: '1',
        }),
      });
      view = new AIModelDetailView();
      expect(view['redesigned']).to.equal(redesigned);
      model = {
        id: 'registration',
        name: 'Example',
        provider_name: 'Example',
        model_identifier: 'Model-A',
        has_api_key: true,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        meta_data: {
          label: 'keep',
          gateway: {
            enabled: false,
            model_alias: '  Team/Review-api  ',
            url: 'https://gateway.example.com/v1',
            transport_mode: 'preloop_gateway',
          },
        },
      };
      view['model'] = model;
      view['editPermissions']['loaded'] = true;
      view['editPermissions']['permissions'] = ['edit_ai_models'];
      reload = sinon.stub().resolves();
      view['loadData'] = reload;
      transport.resolves(Response.json(model));
    });

    afterEach(() => {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
      sinon.restore();
    });

    function panel() {
      const panel = document.createElement('div');
      render(view['renderGatewayValidation'](), panel);
      return panel;
    }

    function enableButton() {
      return Array.from(panel().querySelectorAll('sl-button')).find(
        (button) =>
          button.textContent?.trim() === 'Enable Preloop gateway routing'
      );
    }

    function updateBody() {
      expect(transport.callCount).to.equal(1);
      const [path, init] = transport.firstCall.args;
      expect(path).to.equal('/api/v1/ai-models/registration');
      expect(init.method).to.equal('PUT');
      return JSON.parse(init.body);
    }

    it('keeps the saved alias, URL and unrelated metadata without changing the provider ID', async () => {
      expect(enableButton()?.hasAttribute('disabled')).to.be.false;
      if (redesigned) expect(panel().textContent).to.include('Team/Review-api');
      await view['enableGatewayRouting']();
      expect(updateBody()).to.deep.equal({
        meta_data: {
          label: 'keep',
          gateway: {
            enabled: true,
            provider_adapter: 'preloop',
            model_alias: 'Team/Review-api',
            url: 'https://gateway.example.com/v1',
            transport_mode: 'preloop_gateway',
          },
        },
      });
      expect(view['model']?.model_identifier).to.equal('Model-A');
      expect(reload.calledOnce).to.be.true;
    });

    for (const alias of [undefined, '   ']) {
      it(`defaults a ${alias ? 'blank' : 'missing'} alias without inventing a URL`, async () => {
        model.meta_data = { gateway: { enabled: false, model_alias: alias } };
        await view['enableGatewayRouting']();
        expect(updateBody().meta_data.gateway).to.deep.equal({
          enabled: true,
          provider_adapter: 'preloop',
          model_alias: 'example/Model-A',
        });
      });
    }

    it('surfaces an alias refusal without retrying, reloading or changing the registration', async () => {
      const original = structuredClone(model);
      transport.resolves(
        Response.json({ detail: 'Alias in use' }, { status: 409 })
      );
      await view['enableGatewayRouting']();
      expect(updateBody().meta_data.gateway.model_alias).to.equal(
        'Team/Review-api'
      );
      expect(view['validationError']).to.equal('Alias in use');
      expect(view['gatewayEnableInFlight']).to.be.false;
      expect(view['model']).to.deep.equal(original);
      expect(reload.called).to.be.false;
    });

    it('disables Enable without edit permission and refuses the update', async () => {
      view['editPermissions']['permissions'] = ['view_ai_models'];
      expect(enableButton()?.hasAttribute('disabled')).to.be.true;
      await view['enableGatewayRouting']();
      expect(transport.called).to.be.false;
    });

    it('withholds Enable for built-ins, missing credentials and enabled routes', async () => {
      model.is_built_in = true;
      expect(enableButton()).to.be.undefined;
      await view['enableGatewayRouting']();
      model.is_built_in = false;
      model.has_api_key = false;
      expect(enableButton()).to.be.undefined;
      await view['enableGatewayRouting']();
      expect(view['validationError']).to.include(
        'Add upstream API credentials'
      );
      model.has_api_key = true;
      model.meta_data = { gateway: { enabled: true } };
      expect(enableButton()).to.be.undefined;
      expect(transport.called).to.be.false;
    });
  });
}
