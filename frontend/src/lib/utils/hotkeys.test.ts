import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';
import {
	activeBindings, deregister, handle, helpOpen, register, setCurrentRoute,
	type BindingHandle
} from './hotkeys';

class ElementStub {
	isContentEditable = false;
	blur = vi.fn();

	constructor(private selector = 'div') {}

	matches(selectors: string) {
		return selectors.split(',').some((selector) => selector.trim() === this.selector);
	}
}
class InputStub extends ElementStub {}
class TextAreaStub extends ElementStub {}
class SelectStub extends ElementStub {}

let focused: ElementStub | null;
let handles: BindingHandle[];

function bind(key: string, route = '/queue') {
	const action = vi.fn();
	handles.push(register(route, { [key]: { label: key, action } }));
	return action;
}

function press(key: string, options: Partial<KeyboardEvent> = {}) {
	const event = {
		key, ctrlKey: false, altKey: false, metaKey: false, repeat: false,
		preventDefault: vi.fn(), ...options
	};
	handle(event as unknown as KeyboardEvent);
	return event;
}

beforeEach(() => {
	handles = [];
	focused = new ElementStub();
	vi.stubGlobal('document', { get activeElement() { return focused; } });
	vi.stubGlobal('HTMLElement', ElementStub);
	vi.stubGlobal('HTMLInputElement', InputStub);
	vi.stubGlobal('HTMLTextAreaElement', TextAreaStub);
	vi.stubGlobal('HTMLSelectElement', SelectStub);
	helpOpen.set(false);
	setCurrentRoute('/queue');
});

afterEach(() => {
	handles.forEach(deregister);
	helpOpen.set(false);
	vi.unstubAllGlobals();
});

describe('focused controls', () => {
	it('leaves a key alone that the control has used', () => {
		const enter = bind('Enter');
		press('Enter', { defaultPrevented: true });
		expect(enter).not.toHaveBeenCalled();
	});

	it('works after a tick, but keeps Enter and Space for the checkbox', () => {
		const prepare = bind('p');
		const enter = bind('Enter');
		focused = Object.assign(new InputStub(), { type: 'checkbox' });
		press('p');
		press('Enter');
		expect(prepare).toHaveBeenCalledOnce();
		expect(enter).not.toHaveBeenCalled();
	});
});

describe('route dispatch', () => {
	it('uses the current route, supports global bindings and deregisters', () => {
		const home = bind('j', '/');
		const queue = bind('j');
		const global = bind('g', '*');
		expect(press('j').preventDefault).toHaveBeenCalledOnce();
		expect(queue).toHaveBeenCalledOnce();
		expect(home).not.toHaveBeenCalled();
		setCurrentRoute('/');
		press('j');
		press('g');
		expect(home).toHaveBeenCalledOnce();
		expect(global).toHaveBeenCalledOnce();
		deregister(handles[0]);
		expect(press('j').preventDefault).not.toHaveBeenCalled();
		expect(get(activeBindings).some((row) => row.key === 'j')).toBe(false);
	});

	it.each(['ctrlKey', 'altKey', 'metaKey'] as const)('leaves %s combinations alone', (modifier) => {
		const action = bind('j');
		expect(press('j', { [modifier]: true }).preventDefault).not.toHaveBeenCalled();
		expect(action).not.toHaveBeenCalled();
	});
});

describe('focused controls', () => {
	it.each(['button', 'a[href]', 'summary', '[role="button"]', '[role="link"]'])(
		'preserves Enter and Space on %s', (selector) => {
			focused = new ElementStub(selector);
			for (const key of ['Enter', ' ']) {
				const action = bind(key);
				expect(press(key).preventDefault).not.toHaveBeenCalled();
				expect(action).not.toHaveBeenCalled();
			}
			const action = bind('j');
			press('j');
			expect(action).toHaveBeenCalledOnce();
		}
	);

	it.each([new ElementStub(), new ElementStub('a'), null])('dispatches activation keys elsewhere', (element) => {
		focused = element;
		for (const key of ['Enter', ' ']) {
			const action = bind(key);
			expect(press(key).preventDefault).toHaveBeenCalledOnce();
			expect(action).toHaveBeenCalledOnce();
		}
	});

	it.each([InputStub, TextAreaStub, SelectStub, ElementStub])('protects editable fields', (Element) => {
		focused = new Element();
		focused.isContentEditable = Element === ElementStub;
		const action = bind('j');
		const escape = bind('Escape');
		expect(press('j').preventDefault).not.toHaveBeenCalled();
		press('?');
		expect(get(helpOpen)).toBe(false);
		expect(press('Escape').preventDefault).toHaveBeenCalledOnce();
		expect(focused.blur).toHaveBeenCalledOnce();
		expect(action).not.toHaveBeenCalled();
		expect(escape).not.toHaveBeenCalled();
	});
});

describe('held keys', () => {
	it.each(['Enter', ' ', 'a', 'm', 's', '1', '2', '3', 'ArrowLeft', 'ArrowRight', 'Escape', '?'])(
		'ignores repeated %s', (key) => {
			const action = bind(key);
			expect(press(key, { repeat: true }).preventDefault).not.toHaveBeenCalled();
			expect(action).not.toHaveBeenCalled();
			expect(get(helpOpen)).toBe(false);
		}
	);

	it.each(['j', 'k'])('allows repeated %s navigation', (key) => {
		const action = bind(key);
		press(key, { repeat: true });
		expect(action).toHaveBeenCalledOnce();
	});
});

describe('help modal', () => {
	it.each(['j', 'k', 'Enter', ' ', 'a', 'm', 's', '1', 'ArrowLeft'])(
		'blocks %s behind help, including global bindings', (key) => {
			const action = bind(key, '*');
			helpOpen.set(true);
			press(key);
			expect(action).not.toHaveBeenCalled();
			expect(get(helpOpen)).toBe(true);
		}
	);

	it.each(['Escape', '?'])('closes help with %s without dispatching', (key) => {
		const action = bind(key);
		press('?');
		expect(get(helpOpen)).toBe(true);
		expect(press(key).preventDefault).toHaveBeenCalledOnce();
		expect(get(helpOpen)).toBe(false);
		expect(action).not.toHaveBeenCalled();
	});
});
