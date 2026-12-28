import { expect, fixture, html, oneEvent, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './mcp-server-form';
import './ask-for-server';
import './connect-server';
import type { MCPServerForm } from './mcp-server-form';
import type { RestApiForm } from './rest-api-form';
import {
  manualRow,
  pathParameters,
  suggestedToolName,
  type RestOperationRow,
} from '../utils/rest-api';

const ROOT = '/api/v1/mcp-servers';

function row(
  method: string,
  path: string,
  values: Partial<RestOperationRow> = {}
): RestOperationRow {
  return {
    key: `${method} ${path}`,
    method,
    path,
    tool_name: suggestedToolName(method, path),
    read_only: method === 'GET',
    selected: false,
    origin: 'spec',
    state: 'new',
    changes: [],
    arguments: [],
    ...values,
  };
}

const PREVIEW = {
  title: 'Example CRM',
  digest: 'd'.repeat(64),
  base_urls: ['https://api.example.com/v1'],
  auth: { auth_type: 'api_key', key_name: 'X-Example-Key', key_in: 'header' },
  operations: [
    row('GET', '/profiles'),
    row('POST', '/profiles'),
    row('GET', '/export', { unsupported: 'Uses the matrix parameter style' }),
  ],
};

const SERVER = {
  id: 'server-1',
  name: 'Example CRM',
  url: 'https://api.example.com/v1',
  transport: 'rest-api',
  auth_type: 'bearer',
  auth_config: { token: '***redacted***' },
  connection_mode: 'shared',
  status: 'active',
  grant_revision: 'grant-1',
  created_at: '',
  updated_at: '',
};

const DETAILS = {
  server_id: SERVER.id,
  base_url: SERVER.url,
  read_only: false,
  spec_source: 'url',
  spec_url: 'https://api.example.com/openapi.json',
  base_urls: ['https://api.example.com/v1'],
  revision: 'revision-1',
  pending_review: 3,
  operations: [
    row('GET', '/profiles', {
      selected: true,
      state: 'changed',
      changes: ['New required query parameter team'],
    }),
    row('GET', '/teams'),
    row('GET', '/old', { selected: true, state: 'removed' }),
  ],
  manual_operations: [],
};

describe('rest-api-form', () => {
  let fetchStub: sinon.SinonStub;
  let sent: { method: string; path: string; body: any }[];
  let answers: Record<string, { status?: number; body: unknown }>;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sent = [];
    answers = {};
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = new URL(
        typeof input === 'string' ? input : String(input),
        location.origin
      ).pathname;
      const method = (init?.method ?? 'GET').toUpperCase();
      const answer = answers[`${method} ${path}`];
      if (answer)
        sent.push({
          method,
          path,
          body: init?.body ? JSON.parse(String(init.body)) : undefined,
        });
      return new Response(JSON.stringify(answer?.body ?? {}), {
        status: answer?.status ?? 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
  });

  const find = <T extends Element = HTMLElement>(
    form: RestApiForm,
    selector: string
  ): T => {
    const found = form.shadowRoot!.querySelector<T>(selector);
    expect(found, selector).to.exist;
    return found!;
  };

  async function type(
    form: RestApiForm,
    name: string,
    value: string,
    event = 'sl-input'
  ): Promise<void> {
    const field = find<HTMLInputElement>(form, `[name="${name}"]`);
    field.value = value;
    field.dispatchEvent(new CustomEvent(event, { bubbles: true }));
    await form.updateComplete;
  }

  async function press(form: RestApiForm, id: string): Promise<void> {
    find(form, `[data-testid="${id}"]`).click();
    await form.updateComplete;
  }

  async function choose(form: RestApiForm, key: string): Promise<void> {
    const box = find<HTMLInputElement>(
      form,
      `[data-operation="${key}"] sl-checkbox`
    );
    box.checked = !box.checked;
    box.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
    await form.updateComplete;
  }

  async function confirmHost(form: RestApiForm): Promise<void> {
    const box = find<HTMLInputElement>(form, '[name="confirm_host"]');
    box.checked = true;
    box.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
    await form.updateComplete;
  }

  /** Go back to the source step and read another document. */
  async function readAnother(
    form: RestApiForm,
    address: string,
    preview: object
  ): Promise<void> {
    const back = [
      ...form.shadowRoot!.querySelectorAll<HTMLElement>('.footer sl-button'),
    ].find((button) => button.textContent!.trim() === 'Back')!;
    back.click();
    await form.updateComplete;
    answers[`POST ${ROOT}/rest-api/preview`] = { body: preview };
    await type(form, 'spec_url', address);
    await press(form, 'save');
    await waitUntil(() => form.shadowRoot!.querySelector('[data-operation]'));
  }

  const field = (form: RestApiForm, name: string): string =>
    find<HTMLInputElement>(form, `[name="${name}"]`).value;

  const hosts = (form: RestApiForm): string =>
    form.shadowRoot!.querySelector('[data-testid="host-mismatch"]')
      ?.textContent ?? '';

  const alertText = (form: RestApiForm): string =>
    form.shadowRoot!.querySelector('[role="alert"]')?.textContent ?? '';

  /** Open the dialog through the list of servers, as a person does. */
  async function add(): Promise<{ host: MCPServerForm; form: RestApiForm }> {
    const host = await fixture<MCPServerForm>(
      html`<mcp-server-form .canManageDiscovery=${true}></mcp-server-form>`
    );
    host
      .shadowRoot!.querySelector<HTMLElement>('[data-catalog-id="rest-api"]')!
      .click();
    await host.updateComplete;
    const form = host.shadowRoot!.querySelector('rest-api-form')!;
    await form.updateComplete;
    return { host, form };
  }

  async function read(form: RestApiForm): Promise<void> {
    answers[`POST ${ROOT}/rest-api/preview`] = { body: PREVIEW };
    await type(form, 'spec_url', 'https://api.example.com/openapi.json');
    await press(form, 'save');
    await waitUntil(() => form.shadowRoot!.querySelector('[data-operation]'));
  }

  async function edit(values = {}, details = {}): Promise<RestApiForm> {
    answers[`GET ${ROOT}/server-1/rest-api`] = {
      body: { ...DETAILS, ...details },
    };
    const host = await fixture<MCPServerForm>(
      html`<mcp-server-form
        .canManageDiscovery=${true}
        .server=${{ ...SERVER, ...values }}
      ></mcp-server-form>`
    );
    const form = host.shadowRoot!.querySelector('rest-api-form')!;
    await waitUntil(() => form.shadowRoot!.querySelector('[data-operation]'));
    return form;
  }

  it('publishes only what a person selects', async () => {
    const { host, form } = await add();
    await read(form);

    // Nothing is selected for the person, and writes say what they are.
    expect(form.shadowRoot!.textContent).to.contain('0 of 3 selected');
    expect(find(form, '[data-operation="POST /profiles"]').textContent)
      .to.contain('Can change data')
      .and.to.contain('create_profiles');
    expect(form.shadowRoot!.textContent).to.contain(
      'Requests go to api.example.com'
    );
    await press(form, 'save');
    expect(alertText(form)).to.contain('Enter the credential');

    await type(form, 'secret', 'synthetic-key');
    await press(form, 'save');
    expect(alertText(form)).to.contain('Select at least one operation');

    await press(form, 'select-reads');
    answers[`POST ${ROOT}/rest-api`] = {
      status: 201,
      body: { server: SERVER, rest_api: DETAILS },
    };
    const added = oneEvent(host, 'server-added');
    await press(form, 'save');
    expect((await added).detail.server.id).to.equal('server-1');
    expect(sent.at(-1)!.body).to.deep.equal({
      name: 'Example CRM',
      base_url: 'https://api.example.com/v1',
      tool_prefix: null,
      connection_mode: 'shared',
      auth_type: 'api_key',
      auth_config: {
        api_key: 'synthetic-key',
        key_name: 'X-Example-Key',
        key_in: 'header',
      },
      read_only: true,
      operations: ['GET /profiles'],
      manual_operations: [],
      spec_url: 'https://api.example.com/openapi.json',
      spec_digest: 'd'.repeat(64),
    });
  });

  it('warns about selected writes while the service is read-only', async () => {
    const { form } = await add();
    await read(form);
    await choose(form, 'POST /profiles');
    find(form, '[data-testid="writes-refused"]');
    const toggle = find<HTMLInputElement>(form, '[name="read_only"]');
    toggle.checked = false;
    toggle.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
    await form.updateComplete;
    expect(form.shadowRoot!.querySelector('[data-testid="writes-refused"]')).to
      .not.exist;
  });

  it('keeps the entries when the document cannot be read', async () => {
    const { form } = await add();
    answers[`POST ${ROOT}/rest-api/preview`] = {
      status: 422,
      body: { detail: 'This is not an OpenAPI 3 document.' },
    };
    await type(form, 'spec_url', 'https://api.example.com/docs');
    await press(form, 'save');
    await waitUntil(() => alertText(form));
    expect(alertText(form)).to.contain('not an OpenAPI 3 document');
    expect(find<HTMLInputElement>(form, '[name="spec_url"]').value).to.equal(
      'https://api.example.com/docs'
    );
  });

  it('adds an operation by hand', async () => {
    const { form } = await add();
    await type(form, 'source', 'manual', 'sl-change');
    await press(form, 'save');
    const editor = find<HTMLElement & { updateComplete: Promise<boolean> }>(
      form,
      'rest-operation-editor'
    );
    await editor.updateComplete;
    const path =
      editor.shadowRoot!.querySelector<HTMLInputElement>('[name="path"]')!;
    path.value = '/v1/items/{id}';
    path.dispatchEvent(new CustomEvent('sl-input'));
    await editor.updateComplete;

    await type(form, 'name', 'Items');
    await type(form, 'base_url', 'https://api.example.com');
    await press(form, 'save');
    expect(alertText(form)).to.contain('Add the open operation');

    editor
      .shadowRoot!.querySelector<HTMLElement>('[data-testid="add-operation"]')!
      .click();
    await form.updateComplete;
    expect(form.shadowRoot!.textContent).to.contain('1 of 1 selected');
    answers[`POST ${ROOT}/rest-api`] = { body: { server: SERVER } };
    await press(form, 'save');
    await waitUntil(() => sent.length);
    expect(sent[0].body.operations).to.deep.equal(['GET /v1/items/{id}']);
    expect(sent[0].body.manual_operations[0]).to.include({
      method: 'GET',
      name: 'get_v1_items',
    });
    expect(sent[0].body).to.not.have.property('spec_digest');
  });

  it('shows what changed and publishes the reviewed selection', async () => {
    const form = await edit();
    expect(find(form, '[data-testid="pending"]').textContent).to.contain(
      '3 operations'
    );
    expect(find(form, '[data-operation="GET /profiles"]').textContent)
      .to.contain('Changed')
      .and.to.contain('New required query parameter team');
    const isChosen = (key: string) =>
      find<HTMLInputElement>(form, `[data-operation="${key}"] sl-checkbox`)
        .checked;
    expect(isChosen('GET /profiles')).to.equal(true);
    expect(isChosen('GET /teams')).to.equal(false);
    expect(isChosen('GET /old')).to.equal(false);

    answers[`PUT ${ROOT}/server-1/rest-api`] = { body: DETAILS };
    await press(form, 'save');
    await waitUntil(() => sent.some((item) => item.method === 'PUT'));
    // No setting changed, so the server row is not written.
    expect(sent.filter((item) => item.method === 'PUT')).to.deep.equal([
      {
        method: 'PUT',
        path: `${ROOT}/server-1/rest-api`,
        body: {
          revision: 'revision-1',
          operations: ['GET /profiles'],
          read_only: false,
          manual_operations: [],
        },
      },
    ]);
  });

  it('keeps the selection through a refresh', async () => {
    const form = await edit({}, { pending_review: 0 });
    await choose(form, 'GET /teams');
    answers[`POST ${ROOT}/server-1/rest-api/refresh`] = {
      body: {
        ...DETAILS,
        revision: 'revision-2',
        operations: [...DETAILS.operations, row('GET', '/added')],
      },
    };
    await press(form, 'refresh');
    await waitUntil(() =>
      form.shadowRoot!.querySelector('[data-operation="GET /added"]')
    );
    expect(sent.at(-1)!.body).to.deep.equal({});
    expect(form.shadowRoot!.textContent).to.contain('2 of 4 selected');
  });

  it('asks for the credential when the host changes', async () => {
    const form = await edit();
    await type(form, 'base_url', 'https://api.example.org/v1');
    await press(form, 'save');
    expect(alertText(form)).to.contain('Confirm that requests go to');
    await confirmHost(form);
    await press(form, 'save');
    expect(alertText(form)).to.contain('Enter the credential again');
    expect(sent.some((item) => item.method === 'PUT')).to.equal(false);

    await type(form, 'secret', 'another-key');
    answers[`PUT ${ROOT}/server-1/reviewed`] = { body: SERVER };
    answers[`PUT ${ROOT}/server-1/rest-api`] = { body: DETAILS };
    await press(form, 'save');
    await waitUntil(
      () => sent.filter((item) => item.method === 'PUT').length === 2
    );
    const [settings, review] = sent.filter((item) => item.method === 'PUT');
    expect(settings.body).to.deep.include({
      url: 'https://api.example.org/v1',
      auth_config: { token: 'another-key' },
      expected_grant_revision: 'grant-1',
    });
    expect(review.path).to.equal(`${ROOT}/server-1/rest-api`);
  });

  it('forgets everything the previous document suggested', async () => {
    const { form } = await add();
    await read(form);
    await type(form, 'secret', 'synthetic-key');
    await press(form, 'select-reads');
    const other = {
      title: 'Example Billing',
      digest: 'e'.repeat(64),
      base_urls: ['https://billing.example.org'],
      auth: { auth_type: 'bearer' },
      operations: [row('GET', '/profiles'), row('GET', '/invoices')],
    };
    await readAnother(form, 'https://billing.example.org/openapi.json', other);

    expect(field(form, 'base_url')).to.equal('https://billing.example.org');
    expect(field(form, 'name')).to.equal('Example Billing');
    expect(field(form, 'auth_type')).to.equal('bearer');
    expect(field(form, 'secret')).to.equal('');
    expect(form.shadowRoot!.textContent).to.contain('0 of 2 selected');
    expect(hosts(form)).to.equal('');

    // The name of the header is replaced as well.
    await type(form, 'auth_type', 'api_key', 'sl-change');
    expect(field(form, 'key_name')).to.equal('X-API-Key');
    await type(form, 'secret', 'billing-key');
    await press(form, 'select-reads');
    answers[`POST ${ROOT}/rest-api`] = { body: { server: SERVER } };
    await press(form, 'save');
    await waitUntil(() => sent.at(-1)!.path === `${ROOT}/rest-api`);
    expect(sent.at(-1)!.body).to.deep.include({
      base_url: 'https://billing.example.org',
      spec_url: 'https://billing.example.org/openapi.json',
      spec_digest: 'e'.repeat(64),
      operations: ['GET /profiles', 'GET /invoices'],
    });
  });

  it('keeps the entries when the same document is read again', async () => {
    const { form } = await add();
    await read(form);
    await type(form, 'secret', 'synthetic-key');
    await type(form, 'base_url', 'https://api.example.com/v2');
    await press(form, 'select-reads');
    await readAnother(form, 'https://api.example.com/openapi.json', PREVIEW);
    expect(field(form, 'base_url')).to.equal('https://api.example.com/v2');
    expect(field(form, 'secret')).to.equal('synthetic-key');
    expect(form.shadowRoot!.textContent).to.contain('1 of 3 selected');
  });

  it('forgets the document when operations are entered by hand', async () => {
    const { form } = await add();
    await read(form);
    await type(form, 'secret', 'synthetic-key');
    await press(form, 'select-reads');
    find(form, '.footer sl-button').click();
    await form.updateComplete;
    await type(form, 'source', 'manual', 'sl-change');
    await press(form, 'save');
    expect(field(form, 'base_url')).to.equal('');
    expect(field(form, 'auth_type')).to.equal('none');
    expect(form.shadowRoot!.textContent).to.contain('0 of 0 selected');
    await type(form, 'auth_type', 'bearer', 'sl-change');
    expect(field(form, 'secret')).to.equal('');
  });

  it('asks before requests go to a host the document does not name', async () => {
    const { form } = await add();
    await read(form);
    expect(hosts(form)).to.equal('');
    await type(form, 'base_url', 'https://eu.example.org');
    expect(hosts(form))
      .to.contain('api.example.com')
      .and.to.contain('eu.example.org');
    await expect(form).to.be.accessible();
    await type(form, 'secret', 'synthetic-key');
    await press(form, 'select-reads');
    await press(form, 'save');
    expect(alertText(form)).to.contain('Confirm that requests go to');

    // A confirmation counts for one host only.
    await confirmHost(form);
    await type(form, 'base_url', 'https://us.example.org');
    await press(form, 'save');
    expect(alertText(form)).to.contain('us.example.org');
    expect(sent.some((item) => item.path === `${ROOT}/rest-api`)).to.equal(
      false
    );

    await confirmHost(form);
    answers[`POST ${ROOT}/rest-api`] = { body: { server: SERVER } };
    await press(form, 'save');
    await waitUntil(() => sent.at(-1)!.path === `${ROOT}/rest-api`);
    expect(sent.at(-1)!.body.base_url).to.equal('https://us.example.org');
  });

  it('asks about the host when the document names no server', async () => {
    const { form } = await add();
    await read(form);
    const bare = { ...PREVIEW, digest: 'f'.repeat(64), base_urls: [] };
    await readAnother(form, 'https://example.org/openapi.json', bare);
    expect(field(form, 'base_url')).to.equal('');
    await type(form, 'base_url', 'https://api.example.org');
    expect(hosts(form))
      .to.contain('names no server')
      .and.to.contain('api.example.org');
    await type(form, 'secret', 'synthetic-key');
    await press(form, 'select-reads');
    await press(form, 'save');
    expect(alertText(form)).to.contain('Confirm that requests go to');
    await confirmHost(form);
    answers[`POST ${ROOT}/rest-api`] = { body: { server: SERVER } };
    await press(form, 'save');
    await waitUntil(() => sent.at(-1)!.path === `${ROOT}/rest-api`);
  });

  it('asks about the host again when a refresh finds other servers', async () => {
    const form = await edit({}, { pending_review: 0 });
    expect(hosts(form)).to.equal('');
    await type(form, 'secret', 'synthetic-key');
    answers[`POST ${ROOT}/server-1/rest-api/refresh`] = {
      body: {
        ...DETAILS,
        pending_review: 0,
        revision: 'revision-2',
        base_urls: ['https://new.example.org'],
      },
    };
    await press(form, 'refresh');
    await waitUntil(() => hosts(form));
    expect(hosts(form))
      .to.contain('new.example.org')
      .and.to.contain('api.example.com');
    expect(form.shadowRoot!.textContent).to.not.contain('Nothing changed');
    expect(field(form, 'base_url')).to.equal(SERVER.url);
    expect(field(form, 'secret')).to.equal('');
    await press(form, 'save');
    expect(alertText(form)).to.contain('Confirm that requests go to');
    await confirmHost(form);
    answers[`PUT ${ROOT}/server-1/rest-api`] = { body: DETAILS };
    await press(form, 'save');
    await waitUntil(() => sent.some((item) => item.method === 'PUT'));
  });

  it('keeps a typed key when a refresh only reorders the servers', async () => {
    const urls = ['https://api.example.com/v1', 'https://eu.example.com'];
    const form = await edit({}, { pending_review: 0, base_urls: urls });
    await type(form, 'secret', 'synthetic-key');
    answers[`POST ${ROOT}/server-1/rest-api/refresh`] = {
      body: { ...DETAILS, pending_review: 0, base_urls: [...urls].reverse() },
    };
    await press(form, 'refresh');
    await waitUntil(() =>
      form.shadowRoot!.textContent!.includes('Nothing changed')
    );
    expect(field(form, 'secret')).to.equal('synthetic-key');
  });

  it('asks before requests leave https', async () => {
    const form = await edit();
    await type(form, 'base_url', 'http://api.example.com/v1');
    expect(hosts(form))
      .to.contain('https://api.example.com')
      .and.to.contain('http://api.example.com');
  });

  it('asks about a new host while the servers are unknown', async () => {
    const form = await edit({}, { base_urls: null });
    expect(hosts(form)).to.equal('');
    await type(form, 'base_url', 'https://api.example.org/v1');
    expect(hosts(form)).to.contain('has not read');
  });

  it('does not ask without a document', async () => {
    const form = await edit({}, { base_urls: null, spec_source: 'manual' });
    await type(form, 'base_url', 'https://api.example.org/v1');
    expect(hosts(form)).to.equal('');
  });

  it('is offered where a server can be connected, not where it is asked for', async () => {
    const connect = await fixture<MCPServerForm>(
      html`<connect-server></connect-server>`
    );
    const card = connect.shadowRoot!.querySelector<HTMLElement>(
      '[data-catalog-id="rest-api"]'
    );
    expect(card).to.exist;
    card!.click();
    await connect.updateComplete;
    expect(connect.shadowRoot!.querySelector('rest-api-form')).to.exist;

    const ask = await fixture<MCPServerForm>(
      html`<ask-for-server></ask-for-server>`
    );
    expect(ask.shadowRoot!.querySelector('[data-catalog-id="custom"]')).to
      .exist;
    expect(ask.shadowRoot!.querySelector('[data-catalog-id="rest-api"]')).to.not
      .exist;
  });

  it('is accessible', async () => {
    const form = await edit();
    await expect(form).to.be.accessible();
    await press(form, 'new-operation');
    const editor = find<HTMLElement & { updateComplete: Promise<boolean> }>(
      form,
      'rest-operation-editor'
    );
    await editor.updateComplete;
    editor
      .shadowRoot!.querySelector<HTMLElement>('[data-testid="add-parameter"]')!
      .click();
    await editor.updateComplete;
    await expect(form).to.be.accessible();
  });

  it('names operations and their arguments', () => {
    expect(pathParameters('/a/{id}/b/{other}')).to.deep.equal(['id', 'other']);
    expect(suggestedToolName('DELETE', '/v1/items/{id}')).to.equal(
      'delete_v1_items'
    );
    expect(
      manualRow({
        method: 'POST',
        path: '/items/{id}',
        name: 'x',
        parameters: [{ name: 'q', in: 'query' }],
        body: { schema: {} },
      })
    ).to.deep.include({
      key: 'POST /items/{id}',
      read_only: false,
      arguments: ['id', 'q', 'body'],
    });
  });
});
