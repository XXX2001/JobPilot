/** Dates and times as every screen shows them: the owner's clock, 24 hours, English words. */

/** A time of the server. Without an offset it is UTC. */
export const serverDate = (iso: string): Date =>
	new Date(/(?:Z|[+-]\d{2}:\d{2})$/i.test(iso) ? iso : `${iso}Z`);

/** "30 Dec" */
export const shortDate = (iso: string): string =>
	serverDate(iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });

/** "18:36" */
export const clock = (date: Date): string =>
	date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });

/** "31 Dec 2026, 18:36" */
export const dateTime = (iso: string): string =>
	`${serverDate(iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })}, ${clock(serverDate(iso))}`;
