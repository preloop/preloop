import { expect } from '@open-wc/testing';
import {
  ConnectionState,
  UnifiedWebSocketManager,
  unifiedWebSocketManager,
} from './unified-websocket-manager';

describe('approval stream identity', () => {
  it('waits for the latest authentication before routing to any subscriber', () => {
    const manager = new UnifiedWebSocketManager();
    const seen: string[] = [];
    const socket = { readyState: WebSocket.OPEN, send() {}, close() {} };
    const deliver = (type: string, id?: string): void =>
      manager['handleMessage'](
        new MessageEvent('message', {
          data: JSON.stringify({ type, user: { id } }),
        })
      );
    const change = (sub: string, refresh = false): void => {
      localStorage.setItem(
        'accessToken',
        'header.' + btoa(JSON.stringify({ sub })) + '.'
      );
      window.dispatchEvent(
        new CustomEvent('auth-change', {
          detail: refresh ? { reason: 'refresh' } : undefined,
        })
      );
    };
    manager.subscribe('flow_executions', () => seen.push('execution'));
    manager.subscribe('approvals', () => seen.push('approval'));
    manager.subscribe('*', (event) => {
      if (
        event.type === 'model_gateway_call' ||
        event.type.startsWith('approval_')
      )
        seen.push('wildcard');
    });
    try {
      manager['ws'] = socket as unknown as WebSocket;
      manager['state'] = ConnectionState.CONNECTED;
      change('first');
      deliver('authenticated', 'first');
      deliver('approval_created');
      expect(seen.splice(0)).to.deep.equal(['approval', 'wildcard']);
      deliver('model_gateway_call');
      expect(seen.splice(0)).to.deep.equal(['execution', 'wildcard']);
      manager.refreshPermissions();
      deliver('model_gateway_call');
      deliver('approval_created');
      expect(seen).to.be.empty;
      deliver('authenticated', 'first');
      deliver('model_gateway_call');
      expect(seen.splice(0)).to.deep.equal(['execution', 'wildcard']);
      change('first', true);
      deliver('approval_approved');
      expect(seen.splice(0)).to.deep.equal(['approval', 'wildcard']);
      change('second');
      deliver('approval_created');
      deliver('authenticated', 'first');
      deliver('approval_declined');
      expect(seen).to.be.empty;
      deliver('authenticated', 'second');
      deliver('approval_created');
      expect(seen.splice(0)).to.deep.equal(['approval', 'wildcard']);
      change('first');
      change('second');
      deliver('authenticated', 'first');
      deliver('approval_created');
      deliver('auth_error');
      deliver('approval_expired');
      expect(seen).to.be.empty;
      change('second');
      deliver('authenticated', 'second');
      localStorage.removeItem('accessToken');
      deliver('approval_created');
      expect(seen).to.be.empty;
    } finally {
      manager.destroy();
      localStorage.removeItem('accessToken');
    }
  });
});

describe('unifiedWebSocketManager control messages', () => {
  function deliver(message: unknown): void {
    (
      unifiedWebSocketManager as unknown as {
        handleMessage(event: MessageEvent): void;
      }
    ).handleMessage(
      new MessageEvent('message', { data: JSON.stringify(message) })
    );
  }

  it('does not hand a refused subscription to that topic as news', () => {
    const received: unknown[] = [];
    const unsubscribe = unifiedWebSocketManager.subscribe(
      'device_registered',
      (message) => received.push(message)
    );
    try {
      deliver({
        type: 'subscription_error',
        topic: 'device_registered',
        error: 'Unsupported topic',
      });
      deliver({
        type: 'subscription_ack',
        topic: 'device_registered',
        action: 'subscribed',
      });
      expect(received).to.deep.equal([]);

      deliver({ type: 'device_registered', platform: 'ios' });
      expect(received).to.have.length(1);
    } finally {
      unsubscribe();
    }
  });
});
