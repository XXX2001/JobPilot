<script lang="ts">
	import { errorText } from '$lib/utils/formModel';
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { Button, Card, Field, Fold, Loading } from '$lib/components/ui';
	import ChipInput from './ChipInput.svelte';
	import Switch from './Switch.svelte';

	interface SearchSettings {
		id: number;
		keywords: { include?: string[] };
		excluded_keywords?: { items?: string[] };
		locations?: { items?: string[] };
		salary_min?: number;
		remote_only: boolean;
		excluded_companies?: { items?: string[] };
		daily_limit: number;
		min_match_score: number;
		cv_modification_sensitivity?: string;
		cv_tailoring_enabled?: boolean;
		max_results_per_source?: number;
		max_job_age_days?: number | null;
	}

	let { error = $bindable(''), successMsg = $bindable('') }: { error: string; successMsg: string } =
		$props();

	let saving = $state(false);

	let keywordsInput = $state('');
	let keywords = $state<string[]>([]);
	let excludedKeywordsInput = $state('');
	let excludedKeywords = $state<string[]>([]);
	let locationsInput = $state('');
	let locations = $state<string[]>([]);
	let excludedCompaniesInput = $state('');
	let excludedCompanies = $state<string[]>([]);
	let salaryMin = $state(0);
	let remoteOnly = $state(false);
	let dailyLimit = $state(10);
	let minMatchScore = $state(30);
	let cvModificationSensitivity = $state<'conservative' | 'balanced' | 'aggressive'>('balanced');
	let cvTailoringEnabled = $state(true);
	let maxResultsPerSource = $state(20);
	let maxJobAgeDays = $state<number | null>(null);
	let searchLoading = $state(true);

	async function loadSearch() {
		searchLoading = true;
		try {
			const s = await apiFetch<SearchSettings>('/api/settings/search');
			keywords = s.keywords?.include ?? [];
			excludedKeywords = s.excluded_keywords?.items ?? [];
			locations = s.locations?.items ?? [];
			excludedCompanies = s.excluded_companies?.items ?? [];
			salaryMin = s.salary_min ?? 0;
			remoteOnly = s.remote_only ?? false;
			dailyLimit = s.daily_limit ?? 10;
			minMatchScore = s.min_match_score ?? 30;
			cvModificationSensitivity = (s.cv_modification_sensitivity as 'conservative' | 'balanced' | 'aggressive') ?? 'balanced';
			cvTailoringEnabled = s.cv_tailoring_enabled ?? true;
			maxResultsPerSource = s.max_results_per_source ?? 20;
			maxJobAgeDays = s.max_job_age_days ?? null;
		} catch {
			// not yet configured
		} finally {
			searchLoading = false;
		}
	}

	async function saveSearch() {
		saving = true;
		error = '';
		successMsg = '';
		try {
			await apiFetch('/api/settings/search', {
				method: 'PUT',
				body: JSON.stringify({
					keywords: { include: keywords },
					excluded_keywords: { items: excludedKeywords },
					locations: { items: locations },
					excluded_companies: { items: excludedCompanies },
					salary_min: salaryMin || null,
					remote_only: remoteOnly,
					daily_limit: dailyLimit,
					min_match_score: minMatchScore,
					cv_modification_sensitivity: cvModificationSensitivity,
					cv_tailoring_enabled: cvTailoringEnabled,
					max_results_per_source: maxResultsPerSource,
					max_job_age_days: maxJobAgeDays || null
				})
			});
			successMsg = 'Search settings saved.';
		} catch (e: any) {
			error = errorText(e);
		} finally {
			saving = false;
		}
	}

	function addChip(
		input: string,
		chips: string[],
		setInput: (v: string) => void,
		setChips: (v: string[]) => void
	) {
		const trimmed = input.trim();
		if (trimmed && !chips.includes(trimmed)) {
			setChips([...chips, trimmed]);
		}
		setInput('');
	}

	function removeChip(chip: string, chips: string[], setChips: (v: string[]) => void) {
		setChips(chips.filter((c) => c !== chip));
	}

	// A field that the browser refuses has to be in view: open the fold that holds it.
	function unfold(event: Event) {
		(event.target as HTMLElement).closest('details')?.setAttribute('open', '');
	}

	onMount(() => {
		loadSearch();
	});
</script>

{#if searchLoading}
	<Card title="Job Search Preferences"><Loading rows={5} /></Card>
{:else}
	<form onsubmit={(e) => { e.preventDefault(); saveSearch(); }} oninvalidcapture={unfold}>
		<Card title="Job Search Preferences">
			<div class="grid grid-cols-1 gap-5 md:grid-cols-2">
				<ChipInput id="keywords-input" label="Keywords to include" placeholder="Add keywords..."
					chips={keywords} bind:draft={keywordsInput}
					onadd={() => addChip(keywordsInput, keywords, (v) => (keywordsInput = v), (v) => (keywords = v))}
					onremove={(chip) => removeChip(chip, keywords, (v) => (keywords = v))} />
				<ChipInput id="locations-input" label="Locations" placeholder="Add locations..."
					chips={locations} bind:draft={locationsInput}
					onadd={() => addChip(locationsInput, locations, (v) => (locationsInput = v), (v) => (locations = v))}
					onremove={(chip) => removeChip(chip, locations, (v) => (locations = v))} />
				<ChipInput id="excl-keywords-input" label="Excluded keywords" placeholder="Exclude keywords..."
					chips={excludedKeywords} bind:draft={excludedKeywordsInput}
					onadd={() => addChip(excludedKeywordsInput, excludedKeywords, (v) => (excludedKeywordsInput = v), (v) => (excludedKeywords = v))}
					onremove={(chip) => removeChip(chip, excludedKeywords, (v) => (excludedKeywords = v))} />
				<ChipInput id="excl-companies-input" label="Excluded companies" placeholder="Exclude companies..."
					chips={excludedCompanies} bind:draft={excludedCompaniesInput}
					onadd={() => addChip(excludedCompaniesInput, excludedCompanies, (v) => (excludedCompaniesInput = v), (v) => (excludedCompanies = v))}
					onremove={(chip) => removeChip(chip, excludedCompanies, (v) => (excludedCompanies = v))} />
			</div>

			<div class="grid grid-cols-1 gap-5 md:grid-cols-2">
				<Field label="Daily apply limit" id="daily_limit">
					{#snippet children(a)}<input {...a} type="number" min="1" max="50" bind:value={dailyLimit} class="field" />{/snippet}
				</Field>
				<Field label="Lowest salary (€)" id="salary_min" hint="Compared with the advertised salary on a job's page.">
					{#snippet children(a)}<input {...a} type="number" min="0" step="5000" bind:value={salaryMin} class="field" />{/snippet}
				</Field>
				<Field label="Only recent jobs (days)" id="max_age" hint="Only recent postings are kept.">
					{#snippet children(a)}
						<select {...a} class="field" value={maxJobAgeDays ?? ''}
							onchange={(e) => {
								const v = (e.target as HTMLSelectElement).value;
								maxJobAgeDays = v ? Number(v) : null;
							}}>
							<option value="">No limit</option>
							<option value="1">Past 24 hours</option>
							<option value="3">Past 3 days</option>
							<option value="7">Past week</option>
							<option value="14">Past 2 weeks</option>
							<option value="30">Past month</option>
						</select>
					{/snippet}
				</Field>
				<div class="flex items-center justify-between gap-4">
					<div class="min-w-0">
						<label class="text-sm font-medium" for="remote_only">Remote only</label>
						<p class="text-xs text-muted-foreground">Leaves out on-site jobs.</p>
					</div>
					<Switch id="remote_only" on={remoteOnly} aria-label="Toggle remote only" onclick={() => (remoteOnly = !remoteOnly)} />
				</div>
			</div>

			<div class="flex items-center justify-between gap-4">
				<div class="min-w-0">
					<label class="text-sm font-medium" for="cv-tailoring-toggle">Adapt the CV to each job</label>
					<p class="max-w-[72ch] text-xs text-muted-foreground">JobPilot uses only what your CV holds. If a check fails, it sends your base CV.</p>
				</div>
				<Switch id="cv-tailoring-toggle" on={cvTailoringEnabled} aria-label="Adapt the CV to each job" onclick={() => (cvTailoringEnabled = !cvTailoringEnabled)} />
			</div>

			<Fold label="More">
				<div class="grid grid-cols-1 gap-5 md:grid-cols-2">
					<Field label="Max jobs per source" id="max_results" hint="Lower means fewer calls to a model.">
						{#snippet children(a)}<input {...a} type="number" min="5" max="100" step="5" bind:value={maxResultsPerSource} class="field" />{/snippet}
					</Field>
					<Field label="Match confidence threshold" id="min_score" hint={`${minMatchScore}%`}>
						{#snippet children(a)}<input {...a} type="range" min="0" max="100" step="5" bind:value={minMatchScore} class="h-11 w-full accent-primary" />{/snippet}
					</Field>
					{#if cvTailoringEnabled}
						<Field label="CV Modification Sensitivity" id="cv-sensitivity" hint="How readily JobPilot changes your CV.">
							{#snippet children(a)}
								<select {...a} bind:value={cvModificationSensitivity} class="field">
									<option value="conservative">Conservative — Modify CV for most jobs</option>
									<option value="balanced">Balanced — Only modify when meaningful gaps exist</option>
									<option value="aggressive">Aggressive — Trust my base CV, rarely modify</option>
								</select>
							{/snippet}
						</Field>
					{/if}
				</div>
				<p class="mt-3 max-w-[72ch] text-xs text-muted-foreground">With "Adapt the CV to each job" on, JobPilot adapts your CV before it fills a form and attaches it if every check passed: the edits use only what your CV holds, the PDF compiles and keeps its number of pages. Otherwise it attaches your base CV and the request says why. Switch it off to always send your base CV as it is.</p>
			</Fold>

			<div><Button type="submit" kind="primary" disabled={saving}>{saving ? 'Saving...' : 'Save Preferences'}</Button></div>
		</Card>
	</form>
{/if}
