<script lang="ts">
	import { errorText } from '$lib/utils/formModel';
	import { Button, Chip, Dialog, Loading, Notice, Row, Rows } from '$lib/components/ui';
	import { apiFetch } from '$lib/api';
	import type { Application } from '$lib/types/api';

	// Subset of Application — we only render id / titles / status here.
	type ApplicationOption = Pick<
		Application,
		'id' | 'method' | 'status' | 'applied_at' | 'job_title' | 'company'
	>;

	let {
		open = $bindable(false),
		onLink
	}: {
		open: boolean;
		onLink: (applicationId: number) => Promise<void> | void;
	} = $props();

	let apps = $state<ApplicationOption[]>([]);
	let filter = $state('');
	let loading = $state(false);
	let error = $state<string | null>(null);
	let linking = $state<number | null>(null);

	async function load() {
		loading = true;
		error = null;
		try {
			const body = await apiFetch<{ applications: ApplicationOption[]; total: number }>(
				'/api/applications'
			);
			apps = body.applications ?? [];
		} catch (e) {
			error = errorText(e);
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		if (open) {
			filter = '';
			load();
		}
	});

	const filtered = $derived(
		apps.filter((a) => {
			if (!filter) return true;
			const blob = `${a.id} ${a.job_title ?? ''} ${a.company ?? ''} ${a.status}`.toLowerCase();
			return blob.includes(filter.toLowerCase());
		})
	);

	function close() {
		open = false;
	}

	// The dialog hears Escape itself; this is for when the focus has left it.
	function onKeydown(e: KeyboardEvent) {
		if (open && e.key === 'Escape' && !e.defaultPrevented) close();
	}

	async function pick(appId: number) {
		if (linking !== null) return;
		linking = appId;
		try {
			await onLink(appId);
			open = false;
		} catch (e) {
			error = errorText(e);
		} finally {
			linking = null;
		}
	}
</script>

<svelte:window onkeydown={onKeydown} />

{#if open}
	<Dialog title="Link to application" onclose={close}>
		<div class="flex flex-col gap-3">
			<input
				type="text"
				bind:value={filter}
				placeholder="Title, company or status"
				aria-label="Filter applications"
				class="field w-full"
			/>
			{#if error}<Notice kind="bad">{error}</Notice>{/if}
			{#if loading}
				<Loading label="Loading applications" />
			{:else if filtered.length === 0}
				<p class="py-4 text-sm text-muted-foreground">
					{apps.length === 0 ? 'No applications yet.' : 'No applications match that filter.'}
				</p>
			{:else}
				<div class="px-2.5" aria-busy={linking !== null}>
					<Rows>
						{#each filtered as app (app.id)}
							<Row
								title={app.job_title ?? '—'}
								sub={app.company ?? '—'}
								onclick={() => pick(app.id)}
								class={linking !== null && linking !== app.id ? 'opacity-50' : ''}
							>
								{#snippet side()}<Chip>{app.status.replaceAll('_', ' ')}</Chip>{/snippet}
							</Row>
						{/each}
					</Rows>
				</div>
			{/if}
		</div>
		{#snippet foot()}<Button onclick={close}>Cancel</Button>{/snippet}
	</Dialog>
{/if}
