import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './register-view';
import {
  RegisterView,
  humanizeRegisterError,
  parseBootstrapFragment,
  parsePlanChoice,
  isFreePlanId,
  registerFieldErrors,
} from './register-view';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { readOwnerSetup } from '../../utils/first-owner-setup';
import { startupRetry } from '../../utils/startup-retry';
import { Router } from '../../router';
import { resetPricingContentForTests } from '../../utils/pricing-content';

// The pricing content is read once per page; each test is a fresh page.
beforeEach(() => resetPricingContentForTests());

describe('RegisterView', () => {
  let element: RegisterView;
  let fetchStub: any;

  beforeEach(async () => {
    // Set up minimal BRAND_CONFIG for getBrandConfig()
    (window as any).BRAND_CONFIG = {
      name: 'Test Brand',
      domain: 'test.example.com',
      company: { legal_name: 'Test Co', address: '123 Test', city: 'Test' },
      branding: {
        logo_light: '/logo.svg',
        logo_dark: '/logo-dark.svg',
        favicon: '/favicon.ico',
        primary_color: '#000',
        gradient_product: '',
        gradient_ai: '',
      },
      social: { twitter: '', linkedin: '', instagram: '' },
    };

    element = await fixture(html`<register-view></register-view>`);
    // Stub fetch after initial render so startup requests don't wedge WTR.
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    // Restore fetch after each test
    fetchStub.restore();
    // Clean up BRAND_CONFIG
    delete (window as any).BRAND_CONFIG;
    invalidateApiCaches();
  });

  it('should render the registration form', () => {
    const form = element.shadowRoot?.querySelector('form');
    expect(form).to.exist;
    const usernameInput = element.shadowRoot?.querySelector('#username');
    expect(usernameInput).to.exist;
    const emailInput = element.shadowRoot?.querySelector('#email');
    expect(emailInput).to.exist;
    const passwordInput = element.shadowRoot?.querySelector('#password');
    expect(passwordInput).to.exist;
    const registerButton = element.shadowRoot?.querySelector(
      'sl-button[type="submit"]'
    );
    expect(registerButton).to.exist;
  });

  it('solves a local challenge only when required and resets after a rejected signup', async () => {
    expect(element.shadowRoot!.querySelector('altcha-widget')).to.be.null;
    // Small deterministic ALTCHA v2 challenge from the Python SDK.
    const challenge = {
      parameters: {
        algorithm: 'PBKDF2/SHA-256',
        cost: 20,
        keyLength: 32,
        keyPrefix: 'e4f4174b1a8013f1dde3fc596a987c64',
        nonce: '076101cea59b9a626776c2e40efbcd25',
        salt: '2209a9aa6bc79871f88c650ea5753aaa',
        keySignature:
          'ee4359d4055ab3640d88e994a3bf34d16892a1d54e74c406456aca1e615e35f7',
      },
      signature:
        '39b7fa0bb61b8221842ff39a020f03095d6830a22939f8fb4472050cabb79eb3',
    };
    let submitted: string | undefined;
    fetchStub.callsFake(async (input: string, init?: RequestInit) => {
      if (String(input).endsWith('/auth/register/challenge')) {
        return Response.json(challenge);
      }
      if (String(input).endsWith('/auth/register')) {
        submitted = JSON.parse(String(init?.body)).altcha;
        return Response.json(
          { detail: 'Username already registered' },
          { status: 400 }
        );
      }
      return Response.json({ features: { registration_altcha: true } });
    });
    invalidateApiCaches();
    const el = await fixture<RegisterView>(
      html`<register-view></register-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(
      () => root.querySelector('altcha-widget')?.getState?.() === 'unverified'
    );
    const widget = root.querySelector('altcha-widget')!;
    await widget.verify();
    expect(widget.getState()).to.equal('verified');
    root.querySelector<any>('#username').value = 'jane123';
    root.querySelector<any>('#email').value = 'jane@example.com';
    root.querySelector<any>('#password').value = 'password123';
    root
      .querySelector('form')!
      .dispatchEvent(
        new SubmitEvent('submit', { bubbles: true, cancelable: true })
      );
    await waitUntil(() => !!submitted && widget.getState() === 'unverified');
    const proof = JSON.parse(atob(submitted!));
    expect(proof.challenge).to.deep.equal(challenge);
    expect(proof.solution.counter).to.equal(2);
  });

  it('explains the username rule and refuses a hyphen before contacting the server', async () => {
    const username = element.shadowRoot!.querySelector<any>('#username');
    expect(username.helpText).to.contain('3–50 letters or numbers');
    username.value = 'jane-doe';
    username.dispatchEvent(new Event('sl-input'));
    expect(username.validationMessage).to.contain('letters or numbers');
    element.shadowRoot!.querySelector<any>('#email').value = 'jane@example.com';
    element.shadowRoot!.querySelector<any>('#password').value = 'password123';
    element
      .shadowRoot!.querySelector('form')!
      .dispatchEvent(
        new SubmitEvent('submit', { bubbles: true, cancelable: true })
      );
    await element.updateComplete;
    expect(fetchStub).not.to.have.been.called;
    expect(username.querySelector('.field-error')!.textContent).to.contain(
      'letters or numbers'
    );
    username.value = 'Jane123';
    username.dispatchEvent(new Event('sl-input'));
    expect(username.validationMessage).to.equal('');
  });

  it('matches AuthUserCreate Unicode alphanumeric and code-point length rules', () => {
    for (const username of [
      'Jane123',
      'Élodie',
      '用户甲',
      'abc²',
      'Ⅷ23',
      '𐐀'.repeat(50),
    ]) {
      expect(
        registerFieldErrors({
          username,
          email: 'jane@example.com',
          password: 'password123',
        }),
        username
      ).to.deep.equal({});
    }
    for (const username of [
      'ab',
      'a'.repeat(51),
      '𐐀'.repeat(51),
      'jane-doe',
      'jane_doe',
      'abc ',
      'e\u0301lo',
      'abc\n',
    ]) {
      expect(
        registerFieldErrors({
          username,
          email: 'jane@example.com',
          password: 'password123',
        }),
        username
      ).to.have.keys('username');
    }
    expect(
      humanizeRegisterError('Value error, Username must be alphanumeric')
    ).not.to.contain('Value error');
  });

  it('should show an error message on failed registration', async () => {
    // Stub fetch to simulate a failed registration with error detail
    fetchStub.resolves(
      new Response(JSON.stringify({ detail: 'Email already registered' }), {
        status: 400,
      })
    );

    // Fill in the form fields
    const usernameInput = element.shadowRoot?.querySelector<any>('#username');
    const emailInput = element.shadowRoot?.querySelector<any>('#email');
    const passwordInput = element.shadowRoot?.querySelector<any>('#password');
    usernameInput.value = 'testuser';
    emailInput.value = 'test@example.com';
    passwordInput.value = 'password123';

    const form = element.shadowRoot?.querySelector('form') as HTMLFormElement;
    const submitEvent = new SubmitEvent('submit', {
      bubbles: true,
      cancelable: true,
    });
    form.dispatchEvent(submitEvent);

    // Wait until the error message appears
    await waitUntil(
      () => element.shadowRoot?.querySelector('.error-message'),
      'Error message did not appear'
    );

    const errorMessage = element.shadowRoot?.querySelector('.error-message');
    expect(errorMessage).to.exist;
    expect(errorMessage?.textContent).to.contain('already has an account');
    // Announced, so a screen-reader user hears that sign-up failed.
    expect(errorMessage?.getAttribute('role')).to.equal('alert');
    expect(fetchStub).to.have.been.calledOnce;
  });

  it('says Preloop is still starting and retries by itself', async () => {
    const { delayMs } = startupRetry;
    startupRetry.delayMs = 150;
    let attempts = 0;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      if (!String(input).includes('/auth/register')) return new Response('{}');
      attempts += 1;
      return attempts < 3
        ? new Response('<html>502 Bad Gateway</html>', { status: 502 })
        : new Response(
            JSON.stringify({
              id: 'user-1',
              email_verification_required: true,
              email: 'jane@example.com',
            })
          );
    });
    const notice = () =>
      element.shadowRoot?.querySelector('.starting-message[role="status"]');
    for (const [name, value] of Object.entries({
      username: 'janedoe',
      email: 'jane@example.com',
      password: 'long-enough',
    }))
      element.shadowRoot!.querySelector<any>(`#${name}`).value = value;
    await element.updateComplete;

    element
      .shadowRoot!.querySelector('form')!
      .dispatchEvent(new SubmitEvent('submit', { cancelable: true }));

    await waitUntil(notice, 'the starting notice did not appear');
    expect(notice()!.textContent).to.contain(
      'Preloop is still starting, retrying'
    );
    expect(element.shadowRoot?.querySelector('.error-message')).to.not.exist;
    await waitUntil(() => attempts === 3 && !notice());
    await waitUntil(() =>
      element.shadowRoot?.textContent?.includes('jane@example.com')
    );
    startupRetry.delayMs = delayMs;
  });

  it('should not show an error message on successful registration', async () => {
    // Stub fetch to simulate a successful registration AND a successful
    // auto-login. After registering, the view tries to log the user in
    // automatically so the CLI OAuth consent flow (and any other pending
    // loginRedirect) can continue without bouncing through the sign-in page.
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/v1/auth/token/json')) {
        return new Response(
          JSON.stringify({
            access_token: 'test-token',
            refresh_token: 'test-refresh',
          }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    // Fill in the form fields
    const usernameInput = element.shadowRoot?.querySelector<any>('#username');
    const emailInput = element.shadowRoot?.querySelector<any>('#email');
    const passwordInput = element.shadowRoot?.querySelector<any>('#password');
    usernameInput.value = 'testuser';
    emailInput.value = 'test@example.com';
    passwordInput.value = 'password123';

    const form = element.shadowRoot?.querySelector('form') as HTMLFormElement;
    const submitEvent = new SubmitEvent('submit', {
      bubbles: true,
      cancelable: true,
    });
    form.dispatchEvent(submitEvent);

    // Wait for the async operation to complete
    await new Promise((resolve) => setTimeout(resolve, 100));
    await element.updateComplete;

    // Check that no error message appears
    const errorMessage = element.shadowRoot?.querySelector('.error-message');
    expect(errorMessage).to.not.exist;

    // Both /register and /token/json should have been called.
    expect(fetchStub).to.have.been.calledTwice;
    expect(localStorage.getItem('accessToken')).to.equal('test-token');
    localStorage.removeItem('accessToken');
    localStorage.removeItem('refreshToken');
  });

  it('auto-login after registration ignores a non-local stored return', async () => {
    localStorage.setItem('loginRedirect', '//evil.example/console');
    const goStub = sinon.stub(Router, 'go');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/v1/auth/token/json')) {
        return new Response(JSON.stringify({ access_token: 'test-token' }), {
          status: 200,
        });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    try {
      const field = (id: string) =>
        element.shadowRoot?.querySelector<any>(`#${id}`);
      field('username').value = 'testuser';
      field('email').value = 'test@example.com';
      field('password').value = 'password123';
      element.shadowRoot
        ?.querySelector('form')
        ?.dispatchEvent(
          new SubmitEvent('submit', { bubbles: true, cancelable: true })
        );
      await waitUntil(() => goStub.called);
      expect(goStub).to.have.been.calledWith('/console');
      expect(localStorage.getItem('loginRedirect')).to.equal(null);
    } finally {
      goStub.restore();
      localStorage.removeItem('accessToken');
    }
  });

  function fillAndSubmit(values: {
    username: string;
    email: string;
    password: string;
  }) {
    const field = (id: string) =>
      element.shadowRoot?.querySelector<any>(`#${id}`);
    field('username').value = values.username;
    field('email').value = values.email;
    field('password').value = values.password;
    element.shadowRoot
      ?.querySelector('form')
      ?.dispatchEvent(
        new SubmitEvent('submit', { bubbles: true, cancelable: true })
      );
  }

  for (const [first, redirect, expected] of [
    [true, '', 'models'],
    [false, '', null],
    [true, '/console/authorize', null],
  ] as const) {
    it(`gates setup after auto-login (first=${first}, return=${redirect || 'Home'})`, async () => {
      const go = sinon.stub(Router, 'go');
      try {
        (window as any).BRAND_CONFIG.edition = 'selfhosted';
        if (redirect) localStorage.setItem('loginRedirect', redirect);
        invalidateApiCaches();
        fetchStub.callsFake(async (input: RequestInfo | URL) => {
          const path = String(input);
          if (path.endsWith('/features'))
            return Response.json({
              features: { first_account_pending: first },
            });
          if (path.endsWith('/auth/token/json'))
            return Response.json({ access_token: 'test-token' });
          if (path.endsWith('/auth/users/me'))
            return Response.json({
              id: 'p',
              account_id: 'a',
              permissions: null,
              is_account_owner: true,
            });
          if (path.endsWith('/agent/eligibility'))
            return Response.json({
              enabled: false,
              available: false,
              reason: 'account_off',
              can_manage: true,
              can_choose_model: true,
              model_status: 'missing',
            });
          return Response.json({});
        });
        element = await fixture(html`<register-view></register-view>`);
        fillAndSubmit({
          username: 'testuser',
          email: 'test@example.com',
          password: 'password123',
        });
        await waitUntil(() => go.called);
        expect(go.firstCall.args[0]).to.equal(redirect || '/console');
        setConsoleSession({
          enabled: true,
          permissions: null,
          agentOffered: true,
          cache: new ConsoleReadCache({
            scope: 'one',
            person: 'p',
            effectivePerson: 'p',
            account: 'a',
            accessRevision: '1',
          }),
        });
        expect(await readOwnerSetup(new AbortController().signal)).to.equal(
          expected
        );
      } finally {
        go.restore();
        setConsoleSession(null);
        localStorage.removeItem('accessToken');
        localStorage.removeItem('loginRedirect');
      }
    });
  }

  it('asks for email verification instead of "please sign in" when the auto-login is refused as unverified', async () => {
    const goStub = sinon.stub(Router, 'go');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/v1/auth/token/json')) {
        return new Response(
          JSON.stringify({
            detail: {
              code: 'email_not_verified',
              message: 'Verify your email address to finish signing in.',
              email: 'new@example.com',
            },
          }),
          { status: 403 }
        );
      }
      if (url.includes('/api/v1/auth/resend-verification')) {
        return new Response(JSON.stringify({ message: 'Sent.' }), {
          status: 200,
        });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    try {
      fillAndSubmit({
        username: 'newuser',
        email: 'new@example.com',
        password: 'password123',
      });
      await waitUntil(
        () => element.shadowRoot?.querySelector('#verify-email-pending'),
        'verification notice did not appear'
      );
      const notice = element.shadowRoot!.querySelector(
        '#verify-email-pending'
      )!;
      expect(notice.textContent).to.contain('new@example.com');
      expect(notice.textContent).to.match(/check your email/i);
      expect(goStub).to.not.have.been.called;
      // The form is gone: nothing left to resubmit.
      expect(element.shadowRoot?.querySelector('form')).to.not.exist;

      (
        element.shadowRoot!.querySelector('#resend-verification') as HTMLElement
      ).click();
      await waitUntil(() =>
        fetchStub
          .getCalls()
          .some((c: any) =>
            String(c.args[0]).includes('/auth/resend-verification')
          )
      );
    } finally {
      goStub.restore();
    }
  });

  it('validates empty and malformed fields locally, one message per field', async () => {
    fillAndSubmit({ username: '  ', email: 'not-an-email', password: 'short' });
    await element.updateComplete;
    expect(fetchStub).to.not.have.been.called;
    const under = (id: string) =>
      element.shadowRoot
        ?.querySelector(`#${id} .field-error`)
        ?.textContent?.trim();
    expect(under('username')).to.equal('Choose a username.');
    expect(under('email')).to.equal('Enter a valid email address.');
    expect(under('password')).to.equal('Passwords need at least 8 characters.');
  });

  it('checks the fields before the verification, so its message cannot cover them', async () => {
    const root = element.shadowRoot!;
    // Stands in for the verification checkbox: required and not ticked.
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.required = true;
    root.querySelector('form')!.append(box);
    root.querySelector<any>('#username').value = 'jane-doe';
    root.querySelector<any>('sl-button[type="submit"]').click();
    await waitUntil(
      () => root.querySelector('#username .field-error'),
      'the username message did not appear'
    );
    expect(root.querySelector('#email .field-error')).to.exist;
    expect(fetchStub).to.not.have.been.called;
    const username = root.querySelector<any>('#username');
    username.dispatchEvent(new Event('sl-input'));
    await element.updateComplete;
    expect(username.querySelector('.field-error')).to.not.exist;
  });

  it('does not try to sign in when the server says the address must be verified first', async () => {
    // The refused attempt used to be the first entry in a new account's
    // sign-in record: a failed sign-in nobody made.
    fetchStub.callsFake(
      async () =>
        new Response(
          JSON.stringify({
            email: 'new@example.com',
            email_verification_required: true,
          }),
          { status: 200 }
        )
    );
    fillAndSubmit({
      username: 'newuser',
      email: 'new@example.com',
      password: 'password123',
    });
    await waitUntil(() =>
      element.shadowRoot?.querySelector('#verify-email-pending')
    );
    expect(
      fetchStub
        .getCalls()
        .filter((c: any) => String(c.args[0]).includes('/auth/token'))
    ).to.have.length(0);
  });

  it('does not say "deliverable" for an empty email', async () => {
    fillAndSubmit({ username: 'u', email: '', password: 'password123' });
    await element.updateComplete;
    const text = element.shadowRoot?.querySelector(
      '#email .field-error'
    )?.textContent;
    expect(text).to.contain('Enter your email address.');
    expect(text).to.not.contain('deliverable');
  });

  it('should have a link to the login page', () => {
    const loginLink = element.shadowRoot?.querySelector('a[href="/login"]');
    expect(loginLink).to.exist;
    expect(loginLink?.textContent).to.contain(
      'Already have an account? Sign in'
    );
  });

  it('gives password managers the fields they look for', () => {
    const attr = (id: string) =>
      element.shadowRoot?.querySelector(`#${id}`)?.getAttribute('autocomplete');
    expect(attr('username')).to.equal('username');
    expect(attr('email')).to.equal('email');
    expect(attr('password')).to.equal('new-password');
  });

  it('shows a persistent password rule under the password field', () => {
    const passwordInput = element.shadowRoot?.querySelector<any>('#password');
    expect(passwordInput?.getAttribute('help-text')).to.equal(
      'At least 8 characters.'
    );
  });

  it('humanizes raw pydantic email validation errors', async () => {
    // FastAPI 422 shape: detail is a list of {msg} items. The raw prose must
    // never reach the user.
    fetchStub.resolves(
      new Response(
        JSON.stringify({
          detail: [
            {
              msg: 'value is not a valid email address: The part after the @-sign is a special-use or reserved name that cannot be used with email.',
            },
          ],
        }),
        { status: 422 }
      )
    );

    const usernameInput = element.shadowRoot?.querySelector<any>('#username');
    const emailInput = element.shadowRoot?.querySelector<any>('#email');
    const passwordInput = element.shadowRoot?.querySelector<any>('#password');
    usernameInput.value = 'testuser';
    emailInput.value = 'name@preloop.test';
    passwordInput.value = 'password123';

    const form = element.shadowRoot?.querySelector('form') as HTMLFormElement;
    form.dispatchEvent(
      new SubmitEvent('submit', { bubbles: true, cancelable: true })
    );

    await waitUntil(
      () => element.shadowRoot?.querySelector('.error-message'),
      'Error message did not appear'
    );
    const errorMessage = element.shadowRoot?.querySelector('.error-message');
    expect(errorMessage?.textContent).to.contain(
      "That email address doesn't look deliverable — check the part after the @."
    );
    expect(errorMessage?.textContent).to.not.contain('special-use');
  });

  describe('humanizeRegisterError', () => {
    it('maps pydantic email prose to the first-class string', () => {
      expect(
        humanizeRegisterError(
          'value is not a valid email address: The part after the @-sign is a special-use or reserved name that cannot be used with email.'
        )
      ).to.equal(
        "That email address doesn't look deliverable — check the part after the @."
      );
    });

    it('maps password length errors to the first-class string', () => {
      expect(
        humanizeRegisterError('String should have at least 8 characters')
      ).to.equal('Passwords need at least 8 characters.');
      expect(
        humanizeRegisterError('password must be at least 8 characters')
      ).to.equal('Passwords need at least 8 characters.');
    });

    it('does not treat unrelated length messages as password errors', () => {
      expect(
        humanizeRegisterError('Name should have at least 8 characters')
      ).to.equal("That didn't work: Name should have at least 8 characters");
    });

    it('maps taken username and email to plain copy', () => {
      expect(humanizeRegisterError('Username already registered')).to.equal(
        'That username is taken. Choose another one.'
      );
      expect(humanizeRegisterError('Email already registered')).to.contain(
        'already has an account'
      );
    });

    it('wraps unmapped errors in plain language', () => {
      expect(humanizeRegisterError('Registration is closed')).to.equal(
        "That didn't work: Registration is closed"
      );
    });

    it('falls back on empty messages', () => {
      expect(humanizeRegisterError('')).to.equal('Failed to create an account');
    });
  });

  describe('first-account context', () => {
    it('renders the first-account note when the instance has no users yet', async () => {
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/features')) {
          return new Response(
            JSON.stringify({
              plugins: [],
              features: { registration: true, first_account_pending: true },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      });
      invalidateApiCaches();

      const el = (await fixture(
        html`<register-view></register-view>`
      )) as RegisterView;
      await waitUntil(
        () => el.shadowRoot?.querySelector('.first-account-note'),
        'first-account note did not appear'
      );
      const note = el.shadowRoot?.querySelector('.first-account-note');
      expect(note?.textContent?.replace(/\s+/g, ' ')).to.contain(
        "You're creating the first account on this instance — it becomes the admin account."
      );
    });

    it('omits the note once users exist', async () => {
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/features')) {
          return new Response(
            JSON.stringify({
              plugins: [],
              features: { registration: true, first_account_pending: false },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      });
      invalidateApiCaches();

      const el = (await fixture(
        html`<register-view></register-view>`
      )) as RegisterView;
      await new Promise((resolve) => setTimeout(resolve, 100));
      await el.updateComplete;
      expect(el.shadowRoot?.querySelector('.first-account-note')).to.not.exist;
    });
  });

  describe('parseBootstrapFragment', () => {
    it('extracts the token from a #bootstrap fragment', () => {
      expect(parseBootstrapFragment('#bootstrap=abc123')).to.equal('abc123');
    });

    it('decodes URI-encoded tokens', () => {
      expect(parseBootstrapFragment('#bootstrap=a%2Bb')).to.equal('a+b');
    });

    it('returns empty for other fragments and empty hashes', () => {
      expect(parseBootstrapFragment('')).to.equal('');
      expect(parseBootstrapFragment('#other=1')).to.equal('');
      expect(parseBootstrapFragment('#bootstrap=')).to.equal('');
    });
  });

  describe('bootstrap setup link', () => {
    const featuresResponse = (bootstrapPending: boolean) =>
      new Response(
        JSON.stringify({
          plugins: [],
          features: {
            registration: true,
            first_account_pending: true,
            registration_bootstrap_pending: bootstrapPending,
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      );

    afterEach(() => {
      // Never leak a test fragment into the next test.
      history.replaceState(null, '', window.location.pathname);
      localStorage.removeItem('accessToken');
      localStorage.removeItem('refreshToken');
    });

    it('reads the fragment token, strips it from the URL, and submits it', async () => {
      window.location.hash = '#bootstrap=tok1234567890';
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/features')) {
          return featuresResponse(true);
        }
        if (url.includes('/api/v1/auth/token/json')) {
          return new Response(
            JSON.stringify({
              access_token: 'test-token',
              refresh_token: 'test-refresh',
            }),
            { status: 200 }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      });
      invalidateApiCaches();

      const el = (await fixture(
        html`<register-view></register-view>`
      )) as RegisterView;

      // The fragment is stripped immediately on load.
      expect(window.location.hash).to.equal('');

      const usernameInput = el.shadowRoot?.querySelector<any>('#username');
      const emailInput = el.shadowRoot?.querySelector<any>('#email');
      const passwordInput = el.shadowRoot?.querySelector<any>('#password');
      usernameInput.value = 'firstadmin';
      emailInput.value = 'admin@example.com';
      passwordInput.value = 'password123';

      const form = el.shadowRoot?.querySelector('form') as HTMLFormElement;
      form.dispatchEvent(
        new SubmitEvent('submit', { bubbles: true, cancelable: true })
      );
      await new Promise((resolve) => setTimeout(resolve, 100));
      await el.updateComplete;

      const registerCall = fetchStub
        .getCalls()
        .find((call: any) => String(call.args[0]).includes('/auth/register'));
      expect(registerCall).to.exist;
      const body = JSON.parse(registerCall.args[1].body);
      expect(body.bootstrap_token).to.equal('tok1234567890');
    });

    it('shows no notice when a valid token is present (form looks normal)', async () => {
      window.location.hash = '#bootstrap=tok1234567890';
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/features')) {
          return featuresResponse(true);
        }
        return new Response(JSON.stringify({}), { status: 200 });
      });
      invalidateApiCaches();

      const el = (await fixture(
        html`<register-view></register-view>`
      )) as RegisterView;
      await new Promise((resolve) => setTimeout(resolve, 100));
      await el.updateComplete;

      expect(el.shadowRoot?.querySelector('.bootstrap-notice')).to.not.exist;
      expect(el.shadowRoot?.querySelector('form')).to.exist;
    });

    it('shows the amber setup-link notice when bootstrap is pending and no token is present', async () => {
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/features')) {
          return featuresResponse(true);
        }
        return new Response(JSON.stringify({}), { status: 200 });
      });
      invalidateApiCaches();

      const el = (await fixture(
        html`<register-view></register-view>`
      )) as RegisterView;
      await waitUntil(
        () => el.shadowRoot?.querySelector('.bootstrap-notice'),
        'setup-link notice did not appear'
      );

      const notice = el.shadowRoot?.querySelector('.bootstrap-notice');
      expect(notice?.classList.contains('claimed')).to.be.false;
      expect(notice?.getAttribute('aria-live')).to.equal('assertive');
      expect(notice?.textContent?.replace(/\s+/g, ' ')).to.contain(
        'Setup link required'
      );
      expect(notice?.textContent?.replace(/\s+/g, ' ')).to.contain(
        'Use the link printed at the end of the install, or run create_first_user.py on the server.'
      );
      expect(
        el.shadowRoot?.querySelector('form')?.getAttribute('aria-describedby')
      ).to.equal('bootstrap-notice');
    });

    it('shows the error-red already-claimed notice on a 403 with a token', async () => {
      window.location.hash = '#bootstrap=staletoken123';
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/features')) {
          return featuresResponse(false);
        }
        if (url.includes('/auth/register')) {
          return new Response(
            JSON.stringify({
              detail:
                'Registration is disabled. Please contact an administrator for an invitation.',
            }),
            { status: 403 }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      });
      invalidateApiCaches();

      const el = (await fixture(
        html`<register-view></register-view>`
      )) as RegisterView;

      const usernameInput = el.shadowRoot?.querySelector<any>('#username');
      const emailInput = el.shadowRoot?.querySelector<any>('#email');
      const passwordInput = el.shadowRoot?.querySelector<any>('#password');
      usernameInput.value = 'latecomer';
      emailInput.value = 'late@example.com';
      passwordInput.value = 'password123';

      const form = el.shadowRoot?.querySelector('form') as HTMLFormElement;
      form.dispatchEvent(
        new SubmitEvent('submit', { bubbles: true, cancelable: true })
      );
      await waitUntil(
        () => el.shadowRoot?.querySelector('.bootstrap-notice.claimed'),
        'already-claimed notice did not appear'
      );

      const notice = el.shadowRoot?.querySelector('.bootstrap-notice.claimed');
      expect(notice?.getAttribute('aria-live')).to.equal('assertive');
      expect(notice?.textContent?.replace(/\s+/g, ' ')).to.contain(
        'This instance has already been claimed.'
      );
      expect(notice?.textContent?.replace(/\s+/g, ' ')).to.contain(
        'An admin account exists — ask them to invite you, or sign in'
      );
      // The generic error banner stays hidden for this state.
      expect(el.shadowRoot?.querySelector('.error-message')).to.not.exist;
    });

    it('falls back to the amber notice when the backend demands the setup link', async () => {
      window.location.hash = '#bootstrap=corruptedtoken';
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/features')) {
          return featuresResponse(true);
        }
        if (url.includes('/auth/register')) {
          return new Response(
            JSON.stringify({
              detail:
                'Setup link required. Use the link printed at the end of the install, or run create_first_user.py on the server.',
            }),
            { status: 403 }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      });
      invalidateApiCaches();

      const el = (await fixture(
        html`<register-view></register-view>`
      )) as RegisterView;

      const usernameInput = el.shadowRoot?.querySelector<any>('#username');
      const emailInput = el.shadowRoot?.querySelector<any>('#email');
      const passwordInput = el.shadowRoot?.querySelector<any>('#password');
      usernameInput.value = 'badlink';
      emailInput.value = 'bad@example.com';
      passwordInput.value = 'password123';

      const form = el.shadowRoot?.querySelector('form') as HTMLFormElement;
      form.dispatchEvent(
        new SubmitEvent('submit', { bubbles: true, cancelable: true })
      );
      await waitUntil(
        () =>
          el.shadowRoot?.querySelector('.bootstrap-notice:not(.claimed)') &&
          !el.shadowRoot?.querySelector('.error-message'),
        'setup-link notice did not appear after the 403'
      );

      const notice = el.shadowRoot?.querySelector('.bootstrap-notice');
      expect(notice?.textContent?.replace(/\s+/g, ' ')).to.contain(
        'Setup link required'
      );
    });
  });

  describe('parsePlanChoice', () => {
    it('reads the plan id the pricing page put on the link', () => {
      expect(parsePlanChoice('?plan=free')).to.equal('free');
      expect(parsePlanChoice('?foo=1&plan=Pro')).to.equal('pro');
      expect(parsePlanChoice('?plan=legacy_teams-2')).to.equal(
        'legacy_teams-2'
      );
    });

    it('drops anything that is not a plan id rather than fail a signup', () => {
      expect(parsePlanChoice('')).to.equal('');
      expect(parsePlanChoice('?plan=')).to.equal('');
      expect(parsePlanChoice('?other=free')).to.equal('');
      expect(parsePlanChoice('?plan=<script>')).to.equal('');
      expect(parsePlanChoice('?plan=-nope')).to.equal('');
      expect(parsePlanChoice(`?plan=${'a'.repeat(65)}`)).to.equal('');
    });
  });

  describe('isFreePlanId', () => {
    const PLANS = [
      { id: 'free', name: 'Free', price_monthly: 0, price_annually: 0 },
      { id: 'pro', name: 'Pro', price_monthly: 12, price_annually: 120 },
      {
        id: 'enterprise',
        name: 'Enterprise',
        price_monthly: null,
        price_annually: null,
      },
    ] as any;

    it('accepts the plan a signup can actually land on', () => {
      expect(isFreePlanId(PLANS, 'free')).to.equal(true);
    });

    it('refuses a paid id, which never came from our own link', () => {
      expect(isFreePlanId(PLANS, 'pro')).to.equal(false);
    });

    it('refuses a quoted tier, which cannot be self-served either', () => {
      expect(isFreePlanId(PLANS, 'enterprise')).to.equal(false);
    });

    it('refuses an id the published list does not contain', () => {
      expect(isFreePlanId(PLANS, 'invented')).to.equal(false);
      expect(isFreePlanId([], 'free')).to.equal(false);
    });
  });

  describe('plan carried from the pricing page', () => {
    /** The published ladder, as the pricing page reads it. */
    const CONTENT = {
      pricing: {
        title: 'Pricing',
        lead: '',
        plans: [
          {
            id: 'free',
            name: 'Free',
            price_monthly: 0,
            price_annually: 0,
            deployment: 'cloud',
            features: [],
          },
          {
            id: 'pro',
            name: 'Pro',
            price_monthly: 12,
            price_annually: 120,
            deployment: 'cloud',
            features: [],
          },
        ],
        comparison: null,
        faqs: [],
      },
    };

    /** Submit the form on `el` with throwaway credentials. */
    async function submit(el: RegisterView) {
      const username = el.shadowRoot?.querySelector<any>('#username');
      const email = el.shadowRoot?.querySelector<any>('#email');
      const password = el.shadowRoot?.querySelector<any>('#password');
      username.value = 'newperson';
      email.value = 'new@example.com';
      password.value = 'password123';
      const form = el.shadowRoot?.querySelector('form') as HTMLFormElement;
      form.dispatchEvent(
        new SubmitEvent('submit', { bubbles: true, cancelable: true })
      );
      await waitUntil(
        () =>
          fetchStub
            .getCalls()
            .some((c: any) => String(c.args[0]).includes('/auth/register')),
        'expected a registration request'
      );
      return JSON.parse(
        fetchStub
          .getCalls()
          .find((c: any) => String(c.args[0]).includes('/auth/register'))
          .args[1].body
      );
    }

    /** Mount the form as if the browser were at `search`. */
    async function mountAt(
      search: string,
      opts: { contentStatus?: number } = {}
    ): Promise<RegisterView> {
      history.replaceState(null, '', `/register${search}`);
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/landing-content.json')) {
          return new Response(JSON.stringify(CONTENT), {
            status: opts.contentStatus ?? 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.includes('/api/v1/features')) {
          return new Response(
            JSON.stringify({ plugins: [], features: { registration: true } }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        // No token back: the view falls through to the sign-in page instead
        // of driving the router into the console from a unit test.
        return new Response(JSON.stringify({}), { status: 200 });
      });
      invalidateApiCaches();
      return (await fixture(
        html`<register-view></register-view>`
      )) as RegisterView;
    }

    afterEach(() => {
      history.replaceState(null, '', '/register');
      localStorage.removeItem('accessToken');
      localStorage.removeItem('refreshToken');
    });

    it('records the plan from ?plan= on the new account', async () => {
      const el = await mountAt('?plan=free');
      const body = await submit(el);
      // The answer travels on the row, so it survives the verification email
      // opened in another browser. That is the whole reason it is sent here
      // instead of being kept in this tab.
      expect(body.plan_choice).to.equal('free');
    });

    it('sends nothing for a plain signup, which is what asks on first login', async () => {
      const el = await mountAt('');
      const body = await submit(el);
      expect(body).to.not.have.property('plan_choice');
    });

    it('ignores a mangled plan parameter instead of refusing the signup', async () => {
      const el = await mountAt('?plan=%20%20');
      const body = await submit(el);
      expect(body).to.not.have.property('plan_choice');
      expect(body.username).to.equal('newperson');
    });

    it('never asks for a card here, whatever the link said', async () => {
      const el = await mountAt('?plan=pro');
      await submit(el);
      // Paid plans reach Stripe from the pricing page, never from this form.
      expect(
        fetchStub
          .getCalls()
          .some((c: any) =>
            String(c.args[0]).includes('create-checkout-session')
          )
      ).to.equal(false);
    });

    it('drops a hand-edited paid plan rather than record a phantom choice', async () => {
      // No link we mint says `?plan=pro`: a paid plan goes to Stripe from the
      // pricing page. Honouring one would stamp the account as having chosen,
      // leave it on no plan at all, and suppress the first-login screen for
      // good, which is the state this whole change exists to remove.
      const el = await mountAt('?plan=pro');
      const body = await submit(el);
      expect(body).to.not.have.property('plan_choice');
    });

    it('drops a plan the published list has never heard of', async () => {
      const el = await mountAt('?plan=platinum');
      const body = await submit(el);
      expect(body).to.not.have.property('plan_choice');
    });

    it('asks on first login when the price list cannot be read', async () => {
      // Unverifiable is not the same as free. One extra screen is cheap; an
      // account recorded as having chosen a plan nobody can name is not.
      const el = await mountAt('?plan=free', { contentStatus: 500 });
      const body = await submit(el);
      expect(body).to.not.have.property('plan_choice');
    });

    it('reads the price list only when a plan arrived on the link', async () => {
      const el = await mountAt('');
      await submit(el);
      expect(
        fetchStub
          .getCalls()
          .filter((c: any) =>
            String(c.args[0]).includes('/landing-content.json')
          )
      ).to.have.length(0);
    });
  });
});
