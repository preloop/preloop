import { expect, fixture, html, nextFrame } from '@open-wc/testing';
import type { ReactiveController, ReactiveControllerHost } from 'lit';
import { ConversationRoom } from './conversation-room';

/** A page area with a header, a conversation and a message box that sticks. */
async function mount() {
  const area = await fixture<HTMLElement>(html`
    <div style="height: 300px; overflow-y: auto; position: relative">
      <div id="head" style="height: 200px"></div>
      <div id="reader">
        <div
          id="log"
          style="height: var(--session-room, 200px); overflow: auto"
        ></div>
        <div
          id="dock"
          style="height: 60px; position: sticky; bottom: 0; background: white"
        ></div>
      </div>
    </div>
  `);
  const part = (name: string): HTMLElement =>
    area.querySelector<HTMLElement>('#' + name)!;
  const conversation = Object.assign(part('log'), {
    following: true,
    box: part('log'),
  });
  const controllers: ReactiveController[] = [];
  const host = {
    addController: (added: ReactiveController) => controllers.push(added),
  } as unknown as ReactiveControllerHost;
  new ConversationRoom(host, () => ({
    reader: part('reader'),
    conversation,
    dock: part('dock'),
  }));
  controllers[0].hostUpdated?.();
  const settle = async (): Promise<void> => {
    for (let i = 0; i < 5; i++) await nextFrame();
  };
  await settle();
  return {
    area,
    head: part('head'),
    dock: part('dock'),
    settle,
    /** Pixels of the conversation under the box. */
    covered: () =>
      part('log').getBoundingClientRect().bottom -
      part('dock').getBoundingClientRect().top,
    remove: () => controllers[0].hostDisconnected?.(),
  };
}

describe('ConversationRoom', () => {
  it('keeps the newest turn above the box when the header folds as the box grows', async () => {
    const { area, head, dock, settle, covered, remove } = await mount();
    expect(covered()).to.be.at.most(1);
    const top = area.scrollTop;
    expect(top).to.be.greaterThan(0);
    // The browser holds the text in place, so the position goes down.
    head.style.height = '170px';
    dock.style.height = '110px';
    area.scrollTop = top - 30;
    await settle();
    expect(covered()).to.be.at.most(1);
    remove();
  });

  it('stays where the person scrolled to when the box grows', async () => {
    const { area, dock, settle, covered, remove } = await mount();
    const top = area.scrollTop;
    area.scrollTop = top - 30;
    await settle();
    dock.style.height = '110px';
    await settle();
    expect(area.scrollTop).to.equal(top - 30);
    expect(covered()).to.be.greaterThan(1);
    // Back at the end, it follows again.
    area.scrollTop = area.scrollHeight;
    await settle();
    dock.style.height = '140px';
    await settle();
    expect(covered()).to.be.at.most(1);
    remove();
  });
});
