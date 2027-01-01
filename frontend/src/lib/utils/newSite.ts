/** A site that the owner adds: one address is enough, the names come from it. */

export interface NewSite {
	name: string;
	display_name: string;
	url: string;
}

const GENERIC = new Set(['www', 'jobs', 'job', 'careers', 'career', 'carriere', 'carrieres', 'recrutement', 'emploi']);

/** Null while the text is no web address. "https://" may be left out. */
export function newSite(address: string, company = ''): NewSite | null {
	const text = address.trim();
	let url: URL;
	try {
		url = new URL(/^[a-z][a-z\d+.-]*:\/\//i.test(text) ? text : `https://${text}`);
	} catch {
		return null;
	}
	if (!/^https?:$/.test(url.protocol) || !url.hostname.includes('.')) return null;
	const host = url.hostname.replace(/^www\./, '');
	const labels = host.split('.').slice(0, -1);
	// The jobs of the site carry this name as their company: "jobs.groupe-bel.com" is "Groupe Bel".
	const label = labels.find((part) => !GENERIC.has(part)) ?? labels[0];
	const words = label.split('-').filter(Boolean).map((word) => word[0].toUpperCase() + word.slice(1));
	return { name: host, display_name: company.trim() || words.join(' ') || host, url: url.href };
}
