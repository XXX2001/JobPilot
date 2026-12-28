import { describe, expect, it } from 'vitest';

import { addressProblem, linkTime, reach, waitsFor } from './handover';

describe('waitsFor', () => {
	it('names what the form waits for', () => {
		expect(waitsFor('captcha')).toBe('A CAPTCHA waits for you');
		expect(waitsFor('signin')).toBe('A sign-in waits for you');
		expect(waitsFor('press')).toBe('A button waits for your press');
	});
});

describe('linkTime', () => {
	const now = new Date('2026-12-28T10:00:00Z');
	it('reads a time without a zone as UTC', () => {
		expect(linkTime('2026-12-28T10:14:30', now)).toBe('The link works for 15 minutes.');
		expect(linkTime('2026-12-28T10:14:30Z', now)).toBe('The link works for 15 minutes.');
	});
	it('says when little or nothing is left', () => {
		expect(linkTime('2026-12-28T10:00:40', now)).toBe('The link works for under a minute.');
		expect(linkTime('2026-12-28T09:59:00', now)).toBe('The link has ended.');
		expect(linkTime('not a time', now)).toBe('The link has ended.');
	});
});

describe('addressProblem', () => {
	it.each([
		'',
		'  ',
		'https://laptop.example.ts.net',
		'https://laptop.example.ts.net/',
		'https://laptop.example.ts.net:8443',
		'http://127.0.0.1:8000',
		'http://localhost:8000',
		'http://100.64.0.7:8000',
		'http://[fd7a:115c:a1e0::7]:8000'
	])('accepts %s', (address) => {
		expect(addressProblem(address)).toBe('');
	});
	it.each([
		'https://example.com',
		'http://laptop.example.ts.net',
		'https://laptop.example.ts.net/jobpilot',
		'https://owner@laptop.example.ts.net',
		'https://ts.net',
		'http://10.0.0.5:8000',
		'https://laptop.example.ts.net.example.com',
		'https://laptop.example.ts.net?next=1',
		'laptop.example.ts.net',
		'ftp://127.0.0.1',
		'https://bücher.ts.net',
		'https://..ts.net',
		'https://-.ts.net',
		'https://a%2eb.ts.net'
	])('refuses %s', (address) => {
		expect(addressProblem(address)).toContain('.ts.net');
	});
});

describe('reach', () => {
	const setting = { on: true, address: '', starts_with: 'http://127.0.0.1:8000', alerts: false };
	it('says where a link opens', () => {
		expect(reach({ ...setting, on: false })).toContain('Off');
		expect(reach(setting)).toContain('this computer only');
		expect(
			reach({ ...setting, address: 'https://laptop.example.ts.net', starts_with: 'https://laptop.example.ts.net' })
		).toContain('https://laptop.example.ts.net');
	});
});
