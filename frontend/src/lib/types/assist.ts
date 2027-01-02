export type FormMode = 'off' | 'auto' | 'local' | 'claude';

export interface FormModelStatus {
	mode: FormMode;
	model: string;
	claude_model: string;
	confirmed_at: string | null;
	plain_http_ok: boolean;
	key_set: boolean;
	reachable: boolean | null;
	error: string | null;
	filling: string | null;
	warning: string | null;
	claude_available: boolean;
	what_is_sent: Record<FormMode, string[]>;
	url: string | null;
	url_hidden: boolean;
	url_plain_http: boolean;
}

export interface FormModelInput {
	mode: FormMode;
	url?: string | null;
	model?: string | null;
	plain_http_ok?: boolean;
}

export interface FormModelTestResult {
	ok: boolean;
	results: {
		provider: 'local' | 'claude';
		model: string;
		ok: boolean;
		error: string | null;
		seconds: number;
	}[];
}

export type AnswerClass = 'fact' | 'changes' | 'company' | 'written';
export interface AnswerInput {
	meaning: string;
	value: string;
	answer_class?: AnswerClass;
	language?: string | null;
	company?: string | null;
}
export interface AnswerRow extends Required<AnswerInput> {
	id: number;
	source: string;
	confirmed_at: string;
	review_after: string | null;
	expired: boolean;
}
export interface OpenQuestion {
	id: number;
	job_match_id: number;
	question: string;
	options: string[];
	kind: 'fact' | 'consent' | 'sensitive';
	created_at: string;
	title: string;
	company: string;
}
export interface OpenAnswerBody {
	value?: string;
	remember?: boolean;
	meaning?: string | null;
	// Send only when the owner chose it himself: naming it also overrides the server's privacy check.
	answer_class?: AnswerClass | null;
}
export interface StarterEntry {
	meaning: string;
	question: string;
	answer_class: AnswerClass;
	options: string[];
	answered: boolean;
}
export interface Criteria {
	contracts: string[];
	levels: string[];
	technician_ok: boolean | null;
	regions: string[];
	salary_floor: number | null;
}
export interface CriteriaResponse {
	criteria: (Criteria & { confirmed_at: string }) | null;
}
export type ShortlistLabel = 'want' | 'reject' | null;
export interface ShortlistLabelInput { label: ShortlistLabel }
export interface ShortlistLabelResponse { id: number; owner_label: ShortlistLabel }
export interface ShortlistSampleItem {
	id: number;
	job_id: number;
	title: string;
	company: string;
	location: string | null;
	url: string;
	score: number;
	triage: string;
	triage_reason: string | null;
	triage_quote: string | null;
	triage_missing: string[] | null;
	owner_label: string | null;
}
export interface ShortlistSample { items: ShortlistSampleItem[] }
export interface ShortlistReport {
	wanted_but_skipped: number;
	unwanted_but_kept: number;
	wanted_labelled: number;
	skips_may_hide: boolean;
}

export interface PrepareQuestion {
	id: number;
	question: string;
	options: string[];
	kind: 'fact' | 'consent' | 'sensitive';
}
export interface PrepareAnswer {
	question: string;
	value: string;
	/** Not approved by the owner for these words yet. */
	new: boolean;
	/** A text by the model, not one of the owner's facts. */
	written: boolean;
	/** Which model wrote the text. */
	model?: string | null;
}
export type HandoverKind = 'captcha' | 'signin' | 'press';
export interface PrepareHandover {
	kind: HandoverKind;
	/** Naive UTC. */
	expires_at: string;
}
export interface PhoneLink extends PrepareHandover {
	url: string;
}
export interface PhoneSetting {
	on: boolean;
	/** What the owner typed. Empty: links work on this computer only. */
	address: string;
	starts_with: string;
	/** NTFY_URL is set: the link is also sent there. */
	alerts: boolean;
}
export interface PrepareRequest {
	id: number;
	job_match_id: number;
	/** One job can have several matches. */
	job_id: number;
	title: string;
	company: string;
	apply_url: string;
	host: string;
	status: 'queued' | 'filling' | 'ready' | 'needs_owner' | 'failed' | 'closed';
	waiting_for: 'signin' | 'captcha' | null;
	/** The form waits for the owner now and a phone link exists. The link comes from `/api/handover/link`. */
	handover?: PrepareHandover | null;
	reason: string | null;
	model: string | null;
	/** Which CV went along: the adapted one, or the base CV and why. */
	cv_note?: string | null;
	steps: number;
	seconds: number;
	requested_at: string;
	started_at: string | null;
	finished_at: string | null;
	application_id: number | null;
	application_status: string | null;
	/** Queued by autopilot, not by the owner. */
	auto_picked: boolean;
	unattended?: boolean;
	/** Notices ticked for the owner, in the words of the page. */
	accepted_terms: string[];
	questions: PrepareQuestion[];
	answers: PrepareAnswer[];
}
/** One step of a form, from `/api/prepare/{id}/trace`. It never holds what a field got. */
export interface TraceStep {
	n: number;
	t: string;
	kind: string;
	target: string;
	result: string;
	step?: number | null;
	model?: string | null;
	prompt_tokens?: number | null;
	answer_tokens?: number | null;
	model_s?: number | null;
	pace_s?: number | null;
	work_s?: number | null;
	page_changed?: boolean | null;
	value_len?: number | null;
}
export interface PreparePause {
	reason: 'filling' | 'tabs' | 'daily_limit' | 'pace' | 'site_blocked' | 'form_model' | 'chrome' | 'autopilot' | 'hours' | 'signed_out' | 'attempts';
	message: string;
	/** Naive UTC: read it with `localTime`. */
	until: string | null;
}
export interface PrepareQueue {
	requests: PrepareRequest[];
	pause: PreparePause | null;
	enabled: boolean;
}
export interface PrepareCheck extends PrepareQueue {
	checked: { id: number; outcome: 'confirmed' | 'open' | 'closed' | 'unreadable' }[];
}
export type AutopilotOption =
	| 'accept_terms' | 'auto_pick' | 'send_written' | 'site_profile'
	| 'declare_notices' | 'verify_forms';
/** `custom`: any other mix of options while autopilot is on. */
export type AutopilotLevel = 'off' | 'careful' | 'full' | 'custom';
export type AutopilotStage = 'off' | 'find' | 'prepare' | 'send';
export interface AutopilotStatus extends Record<AutopilotOption, boolean> {
	/** JobPilot sends without a review now. */
	on: boolean;
	/** `run`: started with --autopilot, for this run only. */
	source: 'off' | 'settings' | 'run';
	stage: AutopilotStage;
	/** A level was saved. Before that, JobPilot goes on as it did without levels. */
	chosen: boolean;
	level: AutopilotLevel;
	paused: boolean;
	active_from: string;
	active_until: string;
	confirmed_at: string | null;
	daily_limit: number;
	confirmation: Record<'enabled' | 'prepare' | AutopilotOption, string[]>;
	/** Jobs left for autopilot to pick, and jobs in "Maybe", which it picks after those. */
	apply_first?: number;
	maybe?: number;
	/** While it is on and outside its active hours: when it starts forms again (UTC, no zone). */
	opens_at?: string | null;
}
export interface AutopilotInput extends Record<AutopilotOption, boolean> {
	enabled: boolean;
	stage: Exclude<AutopilotStage, 'send'>;
	active_from: string;
	active_until: string;
	confirm: boolean;
}
/** `/api/browser/signed-in-sites`: which sites JobPilot may open in the owner's session. */
export type SignedInSites = Partial<Record<'linkedin' | 'indeed' | 'wttj', boolean>>;
