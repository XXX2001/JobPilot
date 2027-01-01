import { describe, expect, it } from 'vitest';
import { newSite } from './newSite';

describe('newSite', () => {
	it.each([
		['https://www.groupe-bel.com/fr/', '', 'groupe-bel.com', 'Groupe Bel', 'https://www.groupe-bel.com/fr/'],
		['jobs.example.org/list', '', 'jobs.example.org', 'Example', 'https://jobs.example.org/list'],
		[' acme.fr ', ' Acme SA ', 'acme.fr', 'Acme SA', 'https://acme.fr/']
	])('%s', (address, company, name, display_name, url) => {
		expect(newSite(address, company)).toEqual({ name, display_name, url });
	});

	it.each(['', 'acme', 'two words', 'javascript://x.fr', 'ftp://files.example.org'])('refuses "%s"', (text) => {
		expect(newSite(text)).toBeNull();
	});
});
