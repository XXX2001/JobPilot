<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { apiFetch } from '$lib/api';
	import { Button, Card, Chip, Fold, Loading, Notice, PageHead, Row, Rows } from '$lib/components/ui';
	import ChipInput from '$lib/components/settings/ChipInput.svelte';
	import type {
		BrowserStatus,
		JobSitePasswordStatus,
		ProfileDetails,
		SetupStatus
	} from '$lib/types/api';
	import {
		ONBOARDING_DISMISSED_KEY,
		ONBOARDING_TOTAL_STEPS,
		firstIncompleteStep,
		passwordSaveError
	} from '$lib/utils/onboarding';

	interface SiteItem {
		name: string;
		display_name: string;
		type: string;
		requires_login: boolean;
		base_url: string;
		enabled: boolean;
	}

	// ─── State ─────────────────────────────────────────────────────────────────
	let status = $state<SetupStatus | null>(null);
	let loading = $state(true);
	let error = $state('');

	let step = $state(1);

	// Step 1 — profile, write-only job-site password, and browser sign-ins
	let profile = $state({ full_name: '', email: '', phone: '', location: '', linkedin_url: '' });
	let profileLoaded = $state(false);
	let profileSaving = $state(false);
	let savedProfile = $state('');
	let profileForm = $state<HTMLFormElement>();
	const profileDirty = $derived(JSON.stringify(profile) !== savedProfile);
	const youReady = $derived(profileLoaded && !!profile.full_name.trim() && !!profile.email.trim());
	let toolsRefreshing = $state(false);
	let toolsError = $state('');

	// Keep the password only in the input, never in a shared store or profile payload.
	let passwordInput = $state<HTMLInputElement>();
	let passwordStatus = $state<JobSitePasswordStatus | null>(null);
	let passwordChecking = $state(true);
	let passwordSaving = $state(false);
	let passwordError = $state('');
	let showPassword = $state(false);
	type BrowserViewStatus = BrowserStatus & {
		view_url?: string | null;
		view_password_hint?: string;
	};
	let browser = $state<BrowserViewStatus | null>(null);
	let browserBusy = $state(true);
	let browserError = $state('');
	// LinkedIn is listed by the server only when the owner switched it on.
	const linkedin = $derived(!!browser && 'linkedin' in browser.logged_in);
	const signIns = $derived([
		{ key: 'google' as const, label: 'Google (Gmail)' },
		...(linkedin ? [{ key: 'linkedin' as const, label: 'LinkedIn' }] : [])
	]);

	// Step 2 — CV upload
	let cvUploading = $state(false);
	let cvDone = $state(false);

	// Step 3 — keywords
	let keywords = $state<string[]>([]);
	let keywordInput = $state('');
	let keywordsSaving = $state(false);
	let keywordsSaved = $state(false);

	// Step 4 — source + first batch
	let sites = $state<SiteItem[]>([]);
	let selectedSite = $state('');
	let launching = $state(false);
	let batchLaunched = $state(false);

	const envSnippet = `# .env file (project root). No AI key needed when Claude Code or Codex is installed.
# JobPilot fills forms with the form model that you choose in Settings.`;

	const steps = [
		{ n: 1, label: 'You' },
		{ n: 2, label: 'CV Template' },
		{ n: 3, label: 'Keywords' },
		{ n: 4, label: 'First Batch' }
	];

	// ─── Loaders ─────────────────────────────────────────────────────────────────
	async function load() {
		loading = true;
		error = '';
		try {
			const [setup, details] = await Promise.all([
				apiFetch<SetupStatus>('/api/settings/status'),
				apiFetch<ProfileDetails>('/api/settings/profile')
			]);
			status = setup;
			setProfile(details);
			profileLoaded = true;
			cvDone = status.base_cv_uploaded;
			// Resume on the first step that still needs attention.
			step = firstIncompleteStep(status, profile);
		} catch (e: unknown) {
			error = e instanceof Error ? e.message : 'Failed to load setup status';
		} finally {
			loading = false;
		}
	}

	function setProfile(details: ProfileDetails) {
		profile = {
			full_name: details.full_name,
			email: details.email,
			phone: details.phone ?? '',
			location: details.location ?? '',
			linkedin_url: details.linkedin_url ?? ''
		};
		savedProfile = JSON.stringify(profile);
	}

	async function saveProfile(): Promise<boolean> {
		if (!profileLoaded || profileSaving || !profile.full_name.trim() || !profile.email.trim())
			return false;
		profileSaving = true;
		error = '';
		try {
			const details = await apiFetch<ProfileDetails>('/api/settings/profile', {
				method: 'PUT',
				body: JSON.stringify({
					full_name: profile.full_name.trim(),
					email: profile.email.trim(),
					phone: profile.phone.trim() || null,
					location: profile.location.trim() || null,
					linkedin_url: profile.linkedin_url.trim() || null
				})
			});
			setProfile(details);
			return true;
		} catch (e: unknown) {
			error = e instanceof Error ? e.message : 'Failed to save profile';
			return false;
		} finally {
			profileSaving = false;
		}
	}

	async function loadPasswordStatus() {
		passwordChecking = true;
		passwordError = '';
		try {
			passwordStatus = await apiFetch<JobSitePasswordStatus>('/api/settings/job-site-password');
		} catch {
			passwordError = 'Could not check whether a job-site password is saved.';
		} finally {
			passwordChecking = false;
		}
	}

	async function savePassword(): Promise<boolean> {
		if (!passwordInput || passwordSaving) return false;
		const input = passwordInput;
		passwordSaving = true;
		passwordError = '';
		try {
			passwordStatus = await apiFetch<JobSitePasswordStatus>('/api/settings/job-site-password', {
				method: 'PUT',
				body: JSON.stringify({ password: input.value })
			});
			input.value = '';
			return true;
		} catch (e: unknown) {
			// Never display or log a response/exception that could echo the password.
			passwordError = passwordSaveError(e);
			return false;
		} finally {
			showPassword = false;
			passwordSaving = false;
		}
	}

	async function refreshBrowser(open = false) {
		browserBusy = true;
		browserError = '';
		try {
			browser = await apiFetch<BrowserViewStatus>(open ? '/api/browser/open' : '/api/browser/status', {
				method: open ? 'POST' : 'GET'
			});
		} catch {
			browserError = 'Could not reach the JobPilot Chrome. Try again.';
		} finally {
			browserBusy = false;
		}
	}

	async function refreshTools() {
		toolsRefreshing = true;
		toolsError = '';
		try {
			status = await apiFetch<SetupStatus>('/api/settings/status');
		} catch (e: unknown) {
			toolsError = e instanceof Error ? e.message : 'Failed to check tools';
		} finally {
			toolsRefreshing = false;
		}
	}

	async function loadSites() {
		try {
			sites = await apiFetch<SiteItem[]>('/api/settings/sites');
			// Default the selector to the first already-enabled site, else the first one.
			const enabled = sites.find((s) => s.enabled);
			selectedSite = enabled?.name ?? sites[0]?.name ?? '';
		} catch {
			// Non-critical: the user can still finish onboarding without picking a source.
		}
	}

	// ─── Step 2: CV upload (mirrors SetupWizard.handleCvUpload) ────────────────────
	async function handleCvUpload(e: Event) {
		const file = (e.target as HTMLInputElement).files?.[0];
		if (!file) return;
		cvUploading = true;
		error = '';
		try {
			const fd = new FormData();
			fd.append('file', file, file.name);
			await apiFetch<{ path: string; filename: string; size_bytes: number }>(
				'/api/settings/profile/cv-upload',
				{ method: 'POST', body: fd }
			);
			cvDone = true;
		} catch (e: unknown) {
			error = e instanceof Error ? e.message : 'Upload failed';
		} finally {
			cvUploading = false;
		}
	}

	// ─── Step 3: keywords (mirrors SetupWizard.saveKeywords) ───────────────────────
	function addKeyword() {
		const kw = keywordInput.trim();
		if (kw && !keywords.includes(kw)) {
			keywords = [...keywords, kw];
		}
		keywordInput = '';
	}

	async function saveKeywords() {
		if (keywords.length === 0) return;
		keywordsSaving = true;
		error = '';
		try {
			await apiFetch('/api/settings/search', {
				method: 'PUT',
				body: JSON.stringify({ keywords: { include: keywords } })
			});
			keywordsSaved = true;
		} catch (e: unknown) {
			error = e instanceof Error ? e.message : 'Failed to save keywords';
		} finally {
			keywordsSaving = false;
		}
	}

	// ─── Step 4: enable a source then kick off the first batch ─────────────────────
	async function enableAndRun() {
		if (!selectedSite) return;
		launching = true;
		error = '';
		try {
			await apiFetch(`/api/settings/sites/${selectedSite}`, {
				method: 'PUT',
				body: JSON.stringify({ enabled: true })
			});
			await apiFetch('/api/queue/refresh', { method: 'POST' });
			batchLaunched = true;
		} catch (e: unknown) {
			// 409 = a batch is already running — treat as success (it's kicked off).
			if (e instanceof Error && e.message.includes('409')) {
				batchLaunched = true;
			} else {
				error = e instanceof Error ? e.message : 'Failed to launch first batch';
			}
		} finally {
			launching = false;
		}
	}

	// ─── Navigation ────────────────────────────────────────────────────────────────
	async function next() {
		if (step === 1) {
			if (!youReady || profileSaving || passwordSaving || !profileForm?.reportValidity()) return;
			if (profileDirty && !(await saveProfile())) return;
			if (passwordInput?.value && !(await savePassword())) return;
		}
		if (step < ONBOARDING_TOTAL_STEPS) step += 1;
	}

	function back() {
		if (step > 1) step -= 1;
	}

	/**
	 * Leave onboarding. Records the dismissal so the root-page gate does not
	 * bounce the user straight back here (single auto-redirect per session).
	 */
	function finish() {
		try {
			sessionStorage.setItem(ONBOARDING_DISMISSED_KEY, 'true');
		} catch {
			// sessionStorage may be unavailable (private mode); navigating is enough.
		}
		goto('/');
	}

	onMount(() => {
		load();
		loadPasswordStatus();
		refreshBrowser();
		loadSites();
	});
</script>

<div class="page">
	<PageHead title="Welcome to JobPilot" sub="Four steps">
		<Button kind="quiet" onclick={finish}>Do this later</Button>
	</PageHead>

	<ol class="flex flex-wrap gap-1.5" aria-label="Steps">
		{#each steps as s (s.n)}
			<li
				aria-current={step === s.n ? 'step' : undefined}
				class="inline-flex items-center gap-2 rounded-pill px-3.5 py-2 text-sm {step === s.n
					? 'bg-card font-semibold text-foreground'
					: step > s.n
						? 'text-primary'
						: 'text-muted-foreground'}"
			>
				<span class="tabular-nums">{s.n}</span>
				<span class={step === s.n ? '' : 'sr-only sm:not-sr-only'}>{s.label}</span>
				{#if step > s.n}<span class="sr-only">done</span>{/if}
			</li>
		{/each}
	</ol>

	{#if error}
		<Notice kind="bad" onclose={() => (error = '')}>
			{error}
			{#if !profileLoaded}<Button onclick={load}>Retry setup</Button>{/if}
		</Notice>
	{/if}

	{#if loading}
		<Card><Loading rows={5} /></Card>
	{:else if step === 1}
		<!-- Step 1: everything the owner provides -->
		<Card title="1. You">
			<p class="text-sm text-muted-foreground">Your details for job applications. Full name and email are required.</p>
			<form
				bind:this={profileForm}
				onsubmit={(e) => {
					e.preventDefault();
					saveProfile();
				}}
				class="flex flex-col gap-4"
			>
				<fieldset disabled={!profileLoaded || profileSaving} class="grid gap-5 md:grid-cols-2">
					<label class="flex flex-col gap-1.5 text-sm font-medium">
						<span>Full name</span>
						<input type="text" autocomplete="name" required bind:value={profile.full_name} class="field" />
					</label>
					<label class="flex flex-col gap-1.5 text-sm font-medium">
						<span>Email</span>
						<input type="email" autocomplete="email" required bind:value={profile.email} class="field" />
					</label>
					<label class="flex flex-col gap-1.5 text-sm font-medium">
						<span>Phone <span class="font-normal text-muted-foreground">(optional)</span></span>
						<input type="tel" autocomplete="tel" bind:value={profile.phone} class="field" />
					</label>
					<label class="flex flex-col gap-1.5 text-sm font-medium">
						<span>Location <span class="font-normal text-muted-foreground">(optional)</span></span>
						<input type="text" autocomplete="address-level2" bind:value={profile.location} class="field" />
					</label>
					<label class="flex flex-col gap-1.5 text-sm font-medium md:col-span-2">
						<span>LinkedIn URL <span class="font-normal text-muted-foreground">(optional)</span></span>
						<input type="url" bind:value={profile.linkedin_url} placeholder="https://www.linkedin.com/in/…" class="field" />
					</label>
				</fieldset>
				<div class="flex flex-wrap items-center gap-3">
					<Button
						type="submit"
						disabled={!profileLoaded || profileSaving || !profile.full_name.trim() || !profile.email.trim()}
					>{profileSaving ? 'Saving…' : 'Save profile'}</Button>
					{#if profileLoaded && !profileDirty && profile.full_name.trim() && profile.email.trim()}
						<span role="status" class="text-sm text-green-400">Profile saved</span>
					{/if}
				</div>
			</form>
		</Card>

		<Card title="Job-site password">
			{#snippet actions()}
				<span role="status">
					<Chip tone={passwordStatus?.set ? 'good' : 'plain'}>
						{passwordStatus === null
							? passwordChecking
								? 'Checking…'
								: 'Status unavailable'
							: passwordStatus.set
								? 'Saved'
								: 'Not set'}
					</Chip>
				</span>
			{/snippet}
			<form
				onsubmit={(e) => {
					e.preventDefault();
					savePassword();
				}}
				class="flex flex-col gap-3"
			>
				<p id="job-site-password-help" class="max-w-[72ch] text-sm text-muted-foreground">
					Recommended. Used to create and sign in to accounts on company job sites. Stored encrypted on this machine.
				</p>
				<div class="flex gap-2">
					<label for="job-site-password" class="sr-only">Job-site password (recommended)</label>
					<input
						id="job-site-password"
						type={showPassword ? 'text' : 'password'}
						bind:this={passwordInput}
						autocomplete="new-password"
						required
						minlength={8}
						maxlength={128}
						disabled={passwordSaving}
						aria-describedby="job-site-password-help"
						placeholder="8–128 characters"
						class="field flex-1"
					/>
					<Button
						onclick={() => (showPassword = !showPassword)}
						aria-pressed={showPassword}
						aria-label={showPassword ? 'Hide job-site password' : 'Show job-site password'}
						disabled={passwordSaving}
					>{showPassword ? 'Hide' : 'Show'}</Button>
				</div>
				<div><Button type="submit" disabled={passwordSaving}>{passwordSaving ? 'Saving…' : 'Save password'}</Button></div>
				{#if passwordError}
					<p role="alert" class="text-sm text-red-400">{passwordError}</p>
					{#if passwordStatus === null}
						<div><Button onclick={loadPasswordStatus}>Retry password status</Button></div>
					{/if}
				{/if}
			</form>
		</Card>

		<Card title="JobPilot Chrome sign-ins">
			<p class="max-w-[72ch] text-sm text-muted-foreground">
				Recommended. JobPilot's Chrome is your applications browser: sign in to Google{linkedin ? ' and LinkedIn' : ''} there once.
			</p>
			<div aria-live="polite">
				{#if browser?.running === false}
					<p class="text-sm text-muted-foreground">JobPilot's Chrome is not running</p>
				{:else}
					<Rows>
						{#each signIns as site (site.key)}
							<Row title={site.label}>
								{#snippet side()}
									<span class={browser?.running && browser.logged_in[site.key] ? 'text-green-400' : ''}>
										{browser === null
											? browserBusy
												? 'Checking…'
												: 'Status unavailable'
											: browser.logged_in[site.key]
												? 'Signed in'
												: 'Not signed in'}
									</span>
								{/snippet}
							</Row>
						{/each}
					</Rows>
				{/if}
			</div>
			<div class="flex flex-wrap gap-2.5">
				{#if browser?.view_url}
					<Button href={browser.view_url} target="_blank" rel="noopener" onclick={() => { void refreshBrowser(true); }}>Open the Chrome view</Button>
				{:else}
					<Button onclick={() => refreshBrowser(true)} disabled={browserBusy}>Open sign-in pages</Button>
				{/if}
				<Button onclick={() => refreshBrowser()} disabled={browserBusy}>Refresh</Button>
			</div>
			{#if browserError}<p role="alert" class="text-sm text-red-400">{browserError}</p>{/if}
			{#if browser?.view_url}
				<p class="text-xs text-muted-foreground">
					The Chrome view password is in
					<code>{browser.view_password_hint ?? 'data/chrome-view.password'}</code> on the Docker host.
				</p>
			{/if}
			<Fold label="How to sign in to Google">
				<p class="max-w-[72ch] text-muted-foreground">
					Google refuses a sign-in in the window that JobPilot controls: run
					<code>./jobpilot setup</code> to sign in (with Docker, use the Chrome view), then refresh here.
				</p>
			</Fold>
		</Card>

		<Card title="Tools">
			{#snippet actions()}
				<Button onclick={refreshTools} disabled={toolsRefreshing}>{toolsRefreshing ? 'Checking…' : 'Check tools'}</Button>
			{/snippet}
			{#if toolsError}<p role="alert" class="text-sm text-red-400">{toolsError}</p>{/if}
			<ul class="flex flex-col gap-2 text-sm">
				<li class="flex flex-wrap items-center gap-2">
					<Chip tone={status?.llm_key_set ? 'good' : 'bad'}>{status?.llm_key_set ? 'Ready' : 'Missing'}</Chip>
					<span>{status?.llm_key_set ? 'Writing model found (Claude Code, Codex or an AI key)' : 'No writing model: install and log in to Claude Code or Codex'}</span>
				</li>
				<li class="flex flex-wrap items-center gap-2">
					<Chip tone={status?.tectonic_found ? 'good' : 'bad'}>{status?.tectonic_found ? 'Ready' : 'Missing'}</Chip>
					{#if status?.tectonic_found}
						<span>Tectonic (LaTeX) found</span>
					{:else}
						<span class="[overflow-wrap:anywhere]">Tectonic not found: run <code>python scripts/download_tectonic.py</code></span>
					{/if}
				</li>
			</ul>
			<Fold label="Optional keys">
				<p class="max-w-[72ch] text-muted-foreground">
					JobPilot writes with your logged-in Claude Code or Codex CLI, so no AI key is needed. Optional keys go in a
					<code>.env</code> file at the project root; restart the backend after changing it.
				</p>
				<p class="mt-2 text-muted-foreground">Copy this snippet into your <code>.env</code> file:</p>
				<pre class="mt-1 overflow-x-auto rounded-[14px] bg-background p-3 font-mono text-xs leading-relaxed text-muted-foreground">{envSnippet}</pre>
			</Fold>
		</Card>
	{:else if step === 2}
		<!-- Step 2: CV upload -->
		<Card title="2. Upload your CV template">
			<p class="max-w-[72ch] text-sm text-muted-foreground">
				Upload your base LaTeX CV. JobPilot adapts it for each job inside <code>%%JOBPILOT:marker%%</code> zones.
			</p>
			{#if cvDone}
				<Notice kind="good">CV template uploaded.</Notice>
			{:else}
				<label class="flex min-h-32 cursor-pointer flex-col items-center justify-center gap-2 rounded-[18px] bg-press p-6 text-center text-sm focus-within:ring-2 focus-within:ring-primary hover:bg-muted">
					<input type="file" accept=".tex,.cls,.pdf,.docx" onchange={handleCvUpload} class="sr-only" />
					{#if cvUploading}
						<span class="text-muted-foreground">Uploading / converting…</span>
					{:else}
						<span class="font-semibold">Choose a file</span>
						<span class="text-muted-foreground">.tex or .cls; a .pdf or .docx is converted to LaTeX with your LLM (may take a moment).</span>
					{/if}
				</label>
			{/if}
		</Card>
	{:else if step === 3}
		<!-- Step 3: keywords -->
		<Card title="3. Target keywords">
			<p class="text-sm text-muted-foreground">Enter your target job titles or keywords. You can change these anytime in Settings.</p>
			<ChipInput
				id="onboarding-keywords"
				label="Keywords"
				hint="Press Enter to add each keyword."
				placeholder="e.g. Software Engineer, Python…"
				chips={keywords}
				bind:draft={keywordInput}
				onadd={addKeyword}
				onremove={(kw) => (keywords = keywords.filter((k) => k !== kw))}
			/>
			{#if keywordsSaved}
				<Notice kind="good">Keywords saved.</Notice>
			{:else}
				<div><Button onclick={saveKeywords} disabled={keywords.length === 0 || keywordsSaving}>{keywordsSaving ? 'Saving…' : 'Save keywords'}</Button></div>
			{/if}
		</Card>
	{:else if step === 4}
		<!-- Step 4: enable a source + run first batch -->
		<Card title="4. Enable a source & run your first batch">
			<p class="text-sm text-muted-foreground">Pick a job source to enable, then start your first search. All sources are in Settings.</p>
			{#if batchLaunched}
				<Notice kind="good">First search started. <a href="/queue" class="inline-flex min-h-11 items-center font-semibold underline">View the queue</a></Notice>
			{:else}
				<div class="flex flex-col gap-3 md:flex-row md:items-center">
					<select bind:value={selectedSite} class="field md:max-w-sm" aria-label="Job source">
						{#if sites.length === 0}
							<option value="">No sources available</option>
						{:else}
							{#each sites as s}
								<option value={s.name}>{s.display_name}{s.enabled ? ' (enabled)' : ''}</option>
							{/each}
						{/if}
					</select>
					<Button onclick={enableAndRun} disabled={!selectedSite || launching}>{launching ? 'Launching…' : 'Enable & run first batch'}</Button>
				</div>
			{/if}
		</Card>
	{/if}

	{#if !loading}
		<!-- Footer navigation -->
		<div class="flex flex-wrap items-center justify-between gap-2">
			<div>{#if step > 1}<Button onclick={back}>Back</Button>{/if}</div>
			<div class="flex items-center gap-2">
				<Button kind="quiet" onclick={finish}>Skip for now</Button>
				{#if step < ONBOARDING_TOTAL_STEPS}
					<Button kind="primary" onclick={next} disabled={step === 1 && (!youReady || profileSaving || passwordSaving)}>Next</Button>
				{:else}
					<Button kind="primary" onclick={finish}>Finish</Button>
				{/if}
			</div>
		</div>
	{/if}
</div>
