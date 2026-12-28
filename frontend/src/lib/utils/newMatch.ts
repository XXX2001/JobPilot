/**
 * Today page: fold a live `new_match` WebSocket frame into the "What's new"
 * section. Pure, so the page handler stays a one-liner and this is testable.
 */

import type { MatchBrief, NewMatchesSection } from '$lib/types/today';
import type { NewMatchMsg } from '$lib/types/ws';

/**
 * Return the section with the match where `GET /api/today` lists it. The server sends a frame
 * only for a job the shortlist judged "apply" (backend/monitor/shortlist.py), and that
 * judgement wins over the score: the match goes to the first group, in the order of the scores.
 */
export function addNewMatch(
	section: NewMatchesSection,
	msg: NewMatchMsg,
	now: Date = new Date()
): NewMatchesSection {
	if (section.high_confidence.some((m) => m.id === msg.match_id)) return section;

	const brief: MatchBrief = {
		id: msg.match_id,
		job_id: msg.job_id,
		score: msg.score,
		status: 'new',
		matched_at: now.toISOString(),
		job_title: msg.title,
		company: msg.company
	};
	// The page may list it in another group, from before the shortlist read the posting.
	const others = (rows: MatchBrief[]) =>
		rows.some((m) => m.id === msg.match_id) ? rows.filter((m) => m.id !== msg.match_id) : rows;
	const worth_reviewing = others(section.worth_reviewing);
	const skipped = others(section.skipped);
	const known = worth_reviewing !== section.worth_reviewing || skipped !== section.skipped;
	return {
		...section,
		high_confidence: [brief, ...section.high_confidence].sort((a, b) => b.score - a.score),
		worth_reviewing,
		skipped,
		total: section.total + (known ? 0 : 1)
	};
}
