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
