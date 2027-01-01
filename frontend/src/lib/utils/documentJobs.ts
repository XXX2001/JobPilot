import { apiFetch } from '$lib/api';
import type { Application, QueueMatch } from '$lib/types/api';

/** The job a document was made for, in the words a person knows it by. */
export interface JobName {
	title: string;
	/** Employer and place. */
	employer: string;
}

const named = (title: string, company?: string | null, place?: string | null): JobName => ({
	title,
	employer: [company, place].filter(Boolean).join(', ')
});

/**
 * The names of the jobs behind *matchIds*. A document only carries the number of its
 * match: applied and waiting jobs come from two lists, any other is asked for alone.
 * A match that cannot be read is left out.
 */
export async function loadJobNames(
	matchIds: (number | null | undefined)[]
): Promise<Map<number, JobName>> {
	const names = new Map<number, JobName>();
	const wanted = new Set(matchIds.filter((id): id is number => id != null));
	if (wanted.size === 0) return names;

	const [applications, queue] = await Promise.allSettled([
		apiFetch<{ applications: Application[] }>('/api/applications?limit=200'),
		apiFetch<{ matches: QueueMatch[] }>('/api/queue')
	]);
	if (applications.status === 'fulfilled') {
		for (const a of applications.value.applications) {
			if (a.job_match_id != null && a.job_title) {
				names.set(a.job_match_id, named(a.job_title, a.company, a.location));
			}
		}
	}
	const add = (m: QueueMatch) =>
		names.set(m.id, named(m.job.title, m.job.company, m.job.location));
	if (queue.status === 'fulfilled') queue.value.matches.forEach(add);

	const rest = [...wanted].filter((id) => !names.has(id));
	const found = await Promise.allSettled(rest.map((id) => apiFetch<QueueMatch>(`/api/queue/${id}`)));
	for (const one of found) if (one.status === 'fulfilled') add(one.value);
	return names;
}

/** "30 Dec" */
export const shortDate = (iso: string): string =>
	new Date(iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });

/** The file name of a path, without its folders. */
export const fileName = (path: string): string => path.split(/[\\/]/).pop() ?? path;
