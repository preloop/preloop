import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type TemplateResult,
} from 'lit';
import { customElement, property, state, query } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  LIST_TO_CARDS_BREAKPOINT,
  subscribeNarrowViewport,
  type NarrowViewportSubscription,
} from '../utils/view-mode';

export interface ResourceAction {
  id: string;
  label: string;
  icon?: string;
  variant?:
    | 'default'
    | 'primary'
    | 'success'
    | 'neutral'
    | 'warning'
    | 'danger'
    | 'text';
  /**
   * Render the button outlined rather than solid. Used for destructive
   * actions that should stay legible as "danger" without a solid red block
   * competing with the primary action on the page.
   */
  outline?: boolean;
  /**
   * Push this action away from the ones before it. Separates a destructive
   * action from the everyday ones so it is not clicked by muscle memory.
   */
  separated?: boolean;
  /**
   * Always behind the "More" menu, never a button on the row. For rare,
   * destructive moves on a detail page (Decommission, Remove), so they do
   * not sit at the same weight as Rename.
   */
  menu?: boolean;
  disabled?: boolean;
  loading?: boolean;
  tooltip?: string;
  href?: string;
  onClick?: () => void;
  render?: () => TemplateResult;
}

@customElement('resource-actions')
export class ResourceActions extends LitElement {
  /** Provide either a single array of actions (single resource view or pre-computed) */
  @property({ type: Array }) actions: ResourceAction[] = [];

  /** OR provide an array of action lists from multiple selected items. The component will intersect them by ID. */
  @property({ type: Array }) actionsSets?: ResourceAction[][];

  /** Render all actions behind the overflow menu, useful inside clickable cards. */
  @property({ type: Boolean, attribute: 'menu-only' }) menuOnly = false;
  /** Words on the menu button, in a page header where every page says More. */
  @property({ attribute: 'menu-label' }) menuLabel = '';

  /**
   * Button size, passed straight to Shoelace. Medium is the row and detail
   * page default; the bulk bar asks for small so a row of actions fits inside
   * the toolbar it takes over without making that row taller.
   */
  @property({ type: String }) size: 'small' | 'medium' | 'large' = 'medium';

  /** When false, always show every action instead of collapsing into overflow. */
  @property({ type: Boolean, attribute: 'collapse-overflow' })
  collapseOverflow = true;

  @state() private containerWidth = 0;
  /** True below 640px, where a separated button has no room beside the rest. */
  @state() private narrowViewport = false;
  /**
   * Whether somebody has reached for the menu yet. A list draws this element
   * once per row, and every `sl-menu-item` forces a style recalculation when
   * it renders, so building the closed menus froze long lists (#3749).
   */
  @state() private menuReached = false;
  private resizeObserver!: ResizeObserver;
  private narrowViewportSubscription?: NarrowViewportSubscription;

  @query('.actions-container') container!: HTMLElement;
  @query('.measure-container') measureContainer!: HTMLElement;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        width: 100%;
      }
      .actions-container {
        display: flex;
        gap: var(--sl-spacing-small);
        justify-content: flex-end;
        align-items: center;
        flex-wrap: nowrap;
        width: 100%;
        overflow: hidden;
      }
      .measure-container {
        position: absolute;
        visibility: hidden;
        pointer-events: none;
        display: flex;
        gap: var(--sl-spacing-small);
        width: max-content;
      }
      /* The host cell can be right-aligned (table action cells are), and the
         menu inherits that through the slot, which parks every label far from
         its icon. The menu sets its own alignment. */
      sl-menu {
        text-align: left;
      }
      sl-menu-item::part(base) {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }
      .danger-item::part(base) {
        color: var(--sl-color-danger-600);
      }
      sl-icon[slot='prefix'] {
        font-size: 1rem;
        margin-right: var(--sl-spacing-2x-small);
      }
      .separated {
        margin-left: var(--sl-spacing-large);
      }
    `,
  ];

  connectedCallback() {
    super.connectedCallback();
    this.narrowViewportSubscription = subscribeNarrowViewport((narrow) => {
      this.narrowViewport = narrow;
    }, LIST_TO_CARDS_BREAKPOINT);
    this.narrowViewport = this.narrowViewportSubscription.matches;
    this.resizeObserver = new ResizeObserver((entries) => {
      for (const entry of entries) {
        if (entry.target === this.container) {
          const newWidth = entry.contentRect.width;
          if (Math.abs(this.containerWidth - newWidth) > 1) {
            this.containerWidth = newWidth;
          }
        }
      }
    });
  }

  protected firstUpdated() {
    if (this.container) {
      this.resizeObserver.observe(this.container);
      // Measuring here forces a layout per row. A menu of several actions
      // looks the same at any width, so it can wait for the observer.
      if (this.widthMatters)
        this.containerWidth = this.container.getBoundingClientRect().width;
    }
  }

  /** Everything folds into a menu unless a single action fits beside it. */
  private get widthMatters(): boolean {
    return (
      !this.menuOnly ||
      this.getEffectiveActions().filter((action) => !action.render).length === 1
    );
  }

  private readonly reachMenu = (): void => {
    this.menuReached = true;
  };

  disconnectedCallback() {
    super.disconnectedCallback();
    this.resizeObserver.disconnect();
    this.narrowViewportSubscription?.disconnect();
    this.narrowViewportSubscription = undefined;
  }

  private getEffectiveActions(): ResourceAction[] {
    if (this.actionsSets && this.actionsSets.length > 0) {
      // Find intersection of all action sets by ID
      const baseSet = this.actionsSets[0];
      return baseSet.filter((baseAction) => {
        return this.actionsSets!.every((set) =>
          set.some((a) => a.id === baseAction.id)
        );
      });
    }
    return this.actions || [];
  }

  private renderButton(action: ResourceAction) {
    if (action.render) {
      return action.render();
    }

    const button = html`
      <sl-button
        class=${action.separated ? 'separated' : ''}
        data-action=${action.id}
        size=${this.size}
        variant=${action.variant || 'default'}
        ?outline=${action.outline}
        ?disabled=${action.disabled}
        ?loading=${action.loading}
        href=${action.href || ''}
        @click=${(e: Event) => {
          if (action.href) {
            // Shoelace anchor button handles it
            return;
          }
          if (action.onClick) {
            action.onClick();
          }
        }}
      >
        ${
          action.icon
            ? html`<sl-icon slot="prefix" name=${action.icon}></sl-icon>`
            : ''
        }
        ${action.label}
      </sl-button>
    `;

    if (action.tooltip) {
      return html`
        <sl-tooltip content=${action.tooltip}> ${button} </sl-tooltip>
      `;
    }

    return button;
  }

  private renderMenuItem(action: ResourceAction) {
    const isDanger = action.variant === 'danger';
    const classes = isDanger ? 'danger-item' : '';

    return html`
      <sl-menu-item
        class=${classes}
        data-action=${action.id}
        title=${action.tooltip || nothing}
        aria-description=${action.tooltip || nothing}
        ?disabled=${action.disabled}
        @click=${() => {
          if (action.href) {
            window.location.href = action.href;
          } else if (action.onClick) {
            action.onClick();
          }
        }}
      >
        ${
          action.icon
            ? html`<sl-icon
                slot="prefix"
                name=${action.icon}
                style=${isDanger ? 'color: var(--sl-color-danger-600);' : ''}
              ></sl-icon>`
            : ''
        }
        ${action.label}
      </sl-menu-item>
    `;
  }

  private renderOverflow(actions: ResourceAction[], trailing: boolean) {
    return html`
      <sl-dropdown
        placement=${trailing ? 'bottom-end' : 'bottom-start'}
        @sl-show=${this.reachMenu}
      >
        <sl-button
          slot="trigger"
          @pointerenter=${this.reachMenu}
          @focusin=${this.reachMenu}
          size=${this.size}
          variant="default"
          ?caret=${!this.menuOnly || !!this.menuLabel}
          aria-label=${this.menuLabel ? nothing : trailing ? 'More actions' : 'Resource actions'}
          data-testid=${trailing ? 'more-actions' : nothing}
        >
          ${
            this.menuLabel ||
            html`<sl-icon
              name=${this.menuOnly ? 'three-dots-vertical' : 'three-dots'}
            ></sl-icon>`
          }
        </sl-button>
        <sl-menu>
          ${
            this.menuReached
              ? actions.map((action) => this.renderMenuItem(action))
              : nothing
          }
        </sl-menu>
      </sl-dropdown>
    `;
  }

  render() {
    const allActions = this.getEffectiveActions();
    if (allActions.length === 0) {
      return html`<div class="actions-container"></div>`;
    }
    // Menu-pinned actions never take a slot on the row; they open from a
    // trailing "More" menu so the destructive ones stay last.
    const pinnedMenuActions = this.menuOnly
      ? []
      : allActions.filter((action) => action.menu && !action.render);
    const effectiveActions = pinnedMenuActions.length
      ? allActions.filter((action) => !pinnedMenuActions.includes(action))
      : allActions;
    if (effectiveActions.length === 0) {
      return html`<div class="actions-container" part="container">
        ${this.renderOverflow(pinnedMenuActions, true)}
      </div>`;
    }

    // A separated action (Remove) is pushed away by `--sl-spacing-large`,
    // which the width heuristic below never counted, so on a phone it was
    // pushed straight out of the hidden overflow. Below 640px it moves into
    // the menu instead; above it, its margin joins the measurement.
    const SEPARATED_MARGIN = 20; // --sl-spacing-large (1.25rem)
    const foldSeparated =
      this.narrowViewport &&
      !this.menuOnly &&
      this.collapseOverflow &&
      effectiveActions.length > 1 &&
      effectiveActions.some((action) => action.separated);
    const inlineActions = foldSeparated
      ? effectiveActions.filter((action) => !action.separated)
      : effectiveActions;
    const foldedActions = foldSeparated
      ? effectiveActions.filter((action) => action.separated)
      : [];

    // Heuristics for fitting: a button is approx 120px on average. Gap is 12px (sl-spacing-small).
    // Dropdown toggle is ~40px.
    // If containerWidth is 0 (initial), render all or wait.
    //
    // An action that brings its own element (Talk) has no click handler the
    // menu can call, so it is never folded. Its width is reserved before
    // deciding how many of the other actions fit; restoring it after the
    // fold used to clip it (leftmost, overflow:hidden, flex-end) at
    // intermediate widths.
    const alwaysVisibleActions = inlineActions.filter(
      (action) => action.render
    );
    const foldableActions = inlineActions.filter((action) => !action.render);
    let foldableVisibleCount = this.menuOnly ? 0 : foldableActions.length;

    const separatedMargins =
      inlineActions.filter((action) => action.separated).length *
      SEPARATED_MARGIN;

    if (!this.menuOnly && this.collapseOverflow && this.containerWidth > 0) {
      const estimatedTotalWidth = inlineActions.length * 120 + separatedMargins;

      if (
        estimatedTotalWidth > this.containerWidth &&
        foldableActions.length > 0
      ) {
        const alwaysVisibleWidth = alwaysVisibleActions.length * 120;
        const availableWidthForFoldable =
          this.containerWidth - 50 - alwaysVisibleWidth - separatedMargins;
        foldableVisibleCount = Math.max(
          0,
          Math.floor(availableWidthForFoldable / 120)
        );
      }
    }

    let overflowActions = foldableActions.slice(
      0,
      Math.max(0, foldableActions.length - foldableVisibleCount)
    );

    // If dropping exactly 1, the "..." button takes up space anyway.
    if (
      overflowActions.length === 1 &&
      foldedActions.length === 0 &&
      inlineActions.length * 120 + separatedMargins <= this.containerWidth
    ) {
      overflowActions = [];
    }

    const overflowSet = new Set(overflowActions);
    const visibleActions = inlineActions.filter(
      (action) => !overflowSet.has(action)
    );

    // Destructive actions stay last in the menu, as they are on the row.
    overflowActions = [...overflowActions, ...foldedActions];
    const trailingMenu = pinnedMenuActions.length > 0;
    if (trailingMenu) {
      overflowActions = [...overflowActions, ...pinnedMenuActions];
    }

    return html`
      <div class="actions-container" part="container">
        ${
          overflowActions.length > 0 && !trailingMenu
            ? this.renderOverflow(overflowActions, false)
            : ''
        }
        ${visibleActions.map((action) => this.renderButton(action))}
        ${trailingMenu ? this.renderOverflow(overflowActions, true) : ''}
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'resource-actions': ResourceActions;
  }
}
