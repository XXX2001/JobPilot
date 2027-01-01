<script lang="ts">
	import { page } from '$app/stores';
	import { onMount } from 'svelte';
	import { ApiError, apiFetch } from '$lib/api';
	import { fetchThread } from '$lib/api/gmail';
	import { Button, Card, Chip, Empty, Loading, Notice, PageHead, Row, Rows, Tabs } from '$lib/components/ui';
	import ScoreIndicator from '$lib/components/ScoreIndicator.svelte';
	import { computeScoreBreakdown, type KeywordHits } from '$lib/utils/scoreBreakdown';
	import { dateTime, shortDate } from '$lib/utils/dates';
	import { errorText } from '$lib/utils/formModel';
	import { ArrowLeft, ExternalLink } from 'lucide-svelte';
	import type { QueueMatch, DiffEntry, SetupStatus } from '$lib/types/api';
	import { describeApplyResult, type ApplyResultLike } from '$lib/utils/applyOutcome';

	interface JobScoreResponse {
		job_id: number;
		score: number | null;
		keyword_hits: KeywordHits;
	}

	interface SearchSettingsResponse {
		keywords?: { include?: string[] };
		salary_min?: number | null;
	}

	interface DiffResponse {
		match_id: number;
		diff: DiffEntry[];
		generated_at?: string;
	}

	interface CorrespondenceMessage {
		id: number;
		gmail_message_id: string;
		gmail_thread_id: string;
		from_address: string;
		subject: string | null;
		snippet: string | null;
		received_at: string;
		category: string | null;
		category_confidence: number | null;
		link_method?: string | null;
	}

	// What an attached mail looks like, and what JobPilot went by when it attached it itself.
	const MAIL_KIND: Record<string, string> = {
		interview_invite: 'interview invitation',
		offer: 'offer',
		rejection: 'rejection',
		info_request: 'request for more information',
		ats_ack: 'confirmation'
	};
	const MAIL_LINK: Record<string, string> = {
		sender_domain: 'attached by JobPilot: sent from the site of the form, with the employer\'s name',
		application_system:
			'attached by JobPilot: sent by the application system or job board of the form, with the employer\'s name',
		related_domain:
			'attached by JobPilot: the sender\'s domain is named after the site of the form, which is not proof',
		employer_domain:
			'attached by JobPilot: the sender\'s domain is the employer\'s name, which is not proof',
		thread: 'attached by JobPilot: same conversation as a mail on this application'
	};

	interface CorrespondenceThread {
		application_id: number;
		messages: CorrespondenceMessage[];
	}

	interface ApplicationSummary {
		id: number;
		job_match_id: number | null;
	}

	interface ApplicationListResponse {
		applications: ApplicationSummary[];
		total: number;
	}

	const matchId = $derived(parseInt($page.params.id ?? '0'));

	let matchData = $state<QueueMatch | null>(null);
	const job = $derived(matchData?.job ?? null);
	const score = $derived(matchData?.score ?? 0);
	let diff = $state<DiffEntry[]>([]);
	let loading = $state(true);
	let applyLoading = $state('');
	let error = $state('');
	/** The server does not know this job any more. */
	let gone = $state(false);
	let successMsg = $state('');
	let activeTab = $state<'description' | 'score' | 'diff' | 'emails'>('description');
	let enriching = $state(false);
	let writingLetter = $state(false);

	/** The only way to a first letter: the Letters page lists the matches that already have one. */
	async function writeLetter() {
		writingLetter = true;
		error = '';
		successMsg = '';
		try {
			await apiFetch(`/api/documents/${matchId}/letter/regenerate`, { method: 'POST' });
			successMsg = 'Cover letter written. It is on the Letters page.';
		} catch (e) {
			error = errorText(e);
		} finally {
			writingLetter = false;
		}
	}

	// "Why this score" inputs, composed client-side from existing endpoints:
	// keyword_hits comes from GET /api/jobs/{job_id}/score and the configured
	// include-keywords + salary target come from GET /api/settings/search.
	let keywordHits = $state<KeywordHits>(null);
	let searchSettings = $state<SearchSettingsResponse | null>(null);
	const breakdown = $derived(
		job
			? computeScoreBreakdown(
					keywordHits,
					searchSettings?.keywords?.include ?? [],
					{ min: job.salary_min ?? null, max: job.salary_max ?? null },
					searchSettings?.salary_min ?? null
				)
			: null
	);
	const fmtSalary = (v: number | null) => (v == null ? '—' : `${Math.round(v / 1000)}k€`);

	// Linked-emails state. applicationId is resolved by looking up the
	// Application row whose job_match_id matches the current matchId.
	// Stays null when the user hasn't applied yet — in that case we show a
	// hint instead of an empty thread.
	let applicationId = $state<number | null>(null);
	let linkedMessages = $state<CorrespondenceMessage[]>([]);
	let emailsLoading = $state(false);
	let emailsError = $state('');

	const salary = $derived(() => {
		if (!job) return null;
		if (!job.salary_min && !job.salary_max) return null;
		if (job.salary_min && job.salary_max)
			return `${Math.round(job.salary_min / 1000)}k€ – ${Math.round(job.salary_max / 1000)}k€`;
		if (job.salary_min) return `${Math.round(job.salary_min / 1000)}k€+`;
		return `jusqu'à ${Math.round((job.salary_max ?? 0) / 1000)}k€`;
	});

	const timeAgo = (dateStr?: string) => {
		if (!dateStr) return '';
		const d = new Date(dateStr);
		const now = new Date();
		const hrs = Math.round((now.getTime() - d.getTime()) / 3600000);
		if (hrs < 1) return 'just now';
		if (hrs < 24) return `${hrs}h ago`;
		return `${Math.floor(hrs / 24)}d ago`;
	};

	/** W02: Auto apply is offered only when the server enables automatic submission. */
	let autoSubmitEnabled = $state(false);

	async function load() {
		loading = true;
		error = '';
		gone = false;
		apiFetch<SetupStatus>('/api/settings/status')
			.then((s) => (autoSubmitEnabled = s.auto_submit_enabled))
			.catch(() => (autoSubmitEnabled = false));
		try {
			matchData = await apiFetch<QueueMatch>(`/api/queue/${matchId}`);
			try {
				const diffData = await apiFetch<DiffResponse>(`/api/documents/${matchId}/diff`);
				diff = diffData.diff ?? [];
			} catch {
				diff = [];
			}
			// Fire-and-forget: resolve the application linked to this match so
			// we can light up the "Linked emails" tab. Tracker is the
			// authoritative source for application rows.
			resolveApplicationId();
			// Fire-and-forget: pull keyword_hits + search settings for the
			// "Why this score" breakdown. Non-fatal — the panel degrades
			// gracefully to "all configured keywords missing" if either fails.
			loadScoreBreakdown();
		} catch (e) {
			gone = e instanceof ApiError && e.status === 404;
			if (!gone) error = errorText(e);
		} finally {
			loading = false;
		}
	}

	async function loadScoreBreakdown() {
		if (!matchData) return;
		try {
			const [scoreRes, settingsRes] = await Promise.all([
				apiFetch<JobScoreResponse>(`/api/jobs/${matchData.job_id}/score`),
				apiFetch<SearchSettingsResponse>('/api/settings/search')
			]);
			keywordHits = scoreRes.keyword_hits ?? null;
			searchSettings = settingsRes;
		} catch {
			// Non-fatal: leave defaults so the breakdown still renders.
		}
	}

	async function resolveApplicationId() {
		try {
			// Pull a reasonable window of applications and pick the one whose
			// job_match_id matches. The list endpoint already powers /tracker
			// so the cache should be warm in most sessions.
			const data = await apiFetch<ApplicationListResponse>('/api/applications?limit=200');
			const app = (data.applications ?? []).find((a) => a.job_match_id === matchId);
			if (app) {
				applicationId = app.id;
				loadEmails();
			} else {
				applicationId = null;
			}
		} catch {
			// Non-fatal — emails tab will show an error banner only if the
			// user explicitly opens it and the lookup fails again.
			applicationId = null;
		}
	}

	async function loadEmails() {
		if (applicationId === null) return;
		emailsLoading = true;
		emailsError = '';
		try {
			const thread = (await fetchThread(applicationId)) as CorrespondenceThread;
			linkedMessages = thread.messages ?? [];
		} catch (e) {
			emailsError = errorText(e);
			linkedMessages = [];
		} finally {
			emailsLoading = false;
		}
	}

	let nextActionUrl = $state('');

	async function applyWith(method: string) {
		applyLoading = method;
		error = '';
		successMsg = '';
		try {
			const res = await apiFetch<ApplyResultLike>(`/api/applications/${matchId}/apply`, {
				method: 'POST',
				body: JSON.stringify({ method })
			});
			// Review I10: show the domain outcome, not "HTTP 200 = applied".
			const outcome = describeApplyResult(res);
			if (outcome.ok) {
				successMsg = outcome.text;
				nextActionUrl = outcome.url ?? '';
			} else {
				error = outcome.text;
			}
		} catch (e) {
			error = errorText(e);
		} finally {
			applyLoading = '';
		}
	}

	const isEasyApply = $derived(job?.apply_method === 'easy_apply' || job?.apply_method === 'auto');

	function showTab(tab: typeof activeTab) {
		activeTab = tab;
		if (tab === 'emails' && applicationId !== null && linkedMessages.length === 0 && !emailsLoading) {
			loadEmails();
		}
	}

	async function fetchDescription() {
		enriching = true;
		error = '';
		try {
			const res = await apiFetch<{ status: string; description: string }>(`/api/queue/${matchId}/enrich-description`, { method: 'POST' });
			if (res.description && matchData?.job) {
				matchData = { ...matchData, job: { ...matchData.job, description: res.description } };
			}
		} catch (e) {
			error = errorText(e);
		} finally {
			enriching = false;
		}
	}

	onMount(load);
</script>

<div class="page">
	<div>
		<Button kind="quiet" icon={ArrowLeft} href="/queue" class="-ml-3">Jobs</Button>
	</div>

	{#if error && !loading}
		<Notice kind="bad" onclose={() => (error = '')}>{error}</Notice>
	{/if}

	{#if loading}
		<Loading label="Loading job" rows={5} />
	{:else if gone}
		<PageHead title="This job is no longer in the list" />
		<div><Button href="/queue">Go to Jobs</Button></div>
	{:else if !job}
		<PageHead title="Job" />
		<div><Button onclick={load}>Try again</Button></div>
	{:else}
		<PageHead title={job.title} sub={[job.company, job.location].filter(Boolean).join(' · ')}>
			<ScoreIndicator score={Math.round(score)} />
			<Button icon={ExternalLink} href={job.url} target="_blank" rel="noopener noreferrer">View Listing</Button>
		</PageHead>

		{#if salary() || job.posted_at || job.apply_method}
			<div class="flex flex-wrap items-center gap-2.5 text-sm text-muted-foreground">
				{#if salary()}<span>{salary()}</span>{/if}
				{#if job.posted_at}<span>Posted {timeAgo(job.posted_at)}</span>{/if}
				{#if job.apply_method}<Chip><span class="capitalize">{job.apply_method.replace('_', ' ')}</span></Chip>{/if}
			</div>
		{/if}

		{#if successMsg}
			<Notice kind="good" onclose={() => (successMsg = '')}>
				{successMsg}
				{#if nextActionUrl}
					<a href={nextActionUrl} target="_blank" rel="noopener" class="underline">Open the application page</a>
				{/if}
			</Notice>
		{/if}

		<Card title="Apply">
			<div class="flex flex-wrap items-center gap-2.5">
				{#if autoSubmitEnabled}
					<Button kind="primary" disabled={!!applyLoading} onclick={() => applyWith('auto')}>
						{applyLoading === 'auto' ? 'Starting…' : 'Auto Apply'}
					</Button>
				{/if}
				<Button
					kind={autoSubmitEnabled ? 'plain' : 'primary'}
					disabled={!!applyLoading}
					onclick={() => applyWith('assisted')}
				>
					{applyLoading === 'assisted' ? 'Starting…' : 'Assisted Apply'}
				</Button>
				<Button disabled={!!applyLoading} onclick={() => applyWith('manual')}>
					{applyLoading === 'manual' ? 'Opening…' : 'Open & Apply'}
				</Button>
				<Button disabled={writingLetter} onclick={writeLetter}>
					{writingLetter ? 'Writing…' : 'Write cover letter'}
				</Button>
			</div>
		</Card>

		<Tabs
			label="About this job"
			current={activeTab}
			onpick={showTab}
			items={[
				{ id: 'description', label: 'Description' },
				{ id: 'score', label: 'Why this score' },
				{ id: 'diff', label: 'CV Diff', count: diff.length },
				{ id: 'emails', label: 'Linked Emails', count: linkedMessages.length }
			]}
		/>

		{#if activeTab === 'description'}
			<Card>
				{#if job.description}
					<div class="max-w-[72ch] whitespace-pre-wrap text-base leading-relaxed [overflow-wrap:anywhere]">
						{job.description}
					</div>
				{:else}
					<p class="text-base">No description available for this listing.</p>
				{/if}
				{#if !job.description || job.description.length < 300}
					<div>
						<Button disabled={enriching} onclick={fetchDescription}>
							{enriching ? 'Fetching full description…' : 'Fetch Full Description'}
						</Button>
					</div>
				{/if}
			</Card>
		{:else if activeTab === 'score'}
			<p class="text-sm text-muted-foreground">
				Match score: {Math.round(score)} of 100, from your keywords and your salary target.
			</p>
			<div class="grid gap-5 lg:grid-cols-2">
				<Card title="Matched keywords">
					{#if breakdown && breakdown.matched.length > 0}
						<div class="flex flex-wrap gap-2">
							{#each breakdown.matched as kw (kw)}<Chip tone="good">{kw}</Chip>{/each}
						</div>
					{:else}
						<p class="text-sm text-muted-foreground">No matched keywords recorded for this match.</p>
					{/if}
					{#if breakdown && breakdown.missing.length > 0}
						<h3 class="text-sm font-semibold">Missing keywords</h3>
						<div class="flex flex-wrap gap-2">
							{#each breakdown.missing as kw (kw)}<Chip>{kw}</Chip>{/each}
						</div>
					{/if}
				</Card>
				<Card title="Salary vs target">
					{#snippet actions()}
						{#if breakdown?.salary.meetsTarget === true}<Chip tone="good">Meets target</Chip>
						{:else if breakdown?.salary.meetsTarget === false}<Chip tone="bad">Below target</Chip>
						{:else if breakdown}<Chip>Unknown</Chip>{/if}
					{/snippet}
					{#if breakdown}
						<dl class="grid grid-cols-2 gap-5">
							<div>
								<dt class="text-xs text-muted-foreground">Job range</dt>
								<dd class="text-base font-medium">
									{#if breakdown.salary.jobMin == null && breakdown.salary.jobMax == null}
										Not disclosed
									{:else}
										{fmtSalary(breakdown.salary.jobMin)} – {fmtSalary(breakdown.salary.jobMax)}
									{/if}
								</dd>
							</div>
							<div>
								<dt class="text-xs text-muted-foreground">Your target</dt>
								<dd class="text-base font-medium">{fmtSalary(breakdown.salary.target)}</dd>
							</div>
						</dl>
					{/if}
				</Card>
			</div>
		{:else if activeTab === 'diff'}
			<Card title="CV changes">
				{#if diff.length === 0}
					<Empty title="No CV changes yet." text="The CV is tailored during the job search." />
				{:else}
					<ul class="space-y-5">
						{#each diff as entry, i (i)}
							<li class="max-w-[72ch] space-y-1.5 [overflow-wrap:anywhere]">
								<h3 class="text-sm font-semibold">{entry.section}</h3>
								{#if entry.change_description}
									<p class="text-xs text-muted-foreground">{entry.change_description}</p>
								{/if}
								{#if entry.original_text}
									<p class="text-sm text-muted-foreground line-through">
										<span class="sr-only">Removed: </span>{entry.original_text}
									</p>
								{/if}
								{#if entry.edited_text}
									<p class="text-sm text-green-700 dark:text-green-400">
										<span class="sr-only">Added: </span>{entry.edited_text}
									</p>
								{/if}
							</li>
						{/each}
					</ul>
					<div>
						<Button href="/api/documents/{matchId}/cv/pdf" target="_blank" rel="noopener noreferrer">
							View Tailored CV (PDF)
						</Button>
					</div>
				{/if}
			</Card>
		{:else}
			<Card title="Linked emails">
				{#if applicationId === null}
					<Empty title="No application yet." text="Mails are linked once this job has one." />
				{:else if emailsLoading}
					<Loading label="Loading emails" />
				{:else if emailsError}
					<Notice kind="bad">
						<div class="flex flex-wrap items-center gap-3">
							<p class="min-w-0 flex-1">{emailsError}</p>
							<Button kind="quiet" onclick={loadEmails}>Retry</Button>
						</div>
					</Notice>
				{:else if linkedMessages.length === 0}
					<Empty title="No linked emails yet." text="You can attach one from the Inbox.">
						<Button href="/inbox">Inbox</Button>
					</Empty>
				{:else}
					<Rows>
						{#each linkedMessages as m (m.id)}
							<Row
								title={m.subject ?? '(no subject)'}
								sub={m.category && MAIL_KIND[m.category] ? `Looks like: ${MAIL_KIND[m.category]}` : m.from_address}
								side={shortDate(m.received_at)}
							>
								<div class="max-w-[72ch] space-y-2 text-sm [overflow-wrap:anywhere]">
									<p class="text-xs text-muted-foreground">
										{m.from_address} · {dateTime(m.received_at)}
									</p>
									{#if m.snippet}<p>{m.snippet}</p>{/if}
									{#if (m.category && MAIL_KIND[m.category]) || (m.link_method && MAIL_LINK[m.link_method])}
										<p class="text-xs text-muted-foreground" data-testid="linked-mail-note">
											{#if m.category && MAIL_KIND[m.category]}
												<span class="font-medium text-foreground">Looks like: {MAIL_KIND[m.category]}</span>
											{/if}
											{#if m.link_method && MAIL_LINK[m.link_method]}
												<span class="ml-1">({MAIL_LINK[m.link_method]})</span>
											{/if}
										</p>
									{/if}
								</div>
							</Row>
						{/each}
					</Rows>
				{/if}
			</Card>
		{/if}
	{/if}
</div>
