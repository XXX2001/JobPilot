<script lang="ts">
	import { tick } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { Button } from '$lib/components/ui';
	import type { Application } from '$lib/types/api';
	import { errorText } from '$lib/utils/formModel';
	import { errorBody } from '$lib/utils/prepare';

	/** The owner says whether an application was sent. Nothing here is ever pressed for him. */
	let {
		applicationId,
		job,
		onresolved
	}: {
		applicationId: number;
		/** Names the job for screen readers: several rows have the same buttons. */
		job: string;
		onresolved: (outcome: 'sent' | 'not_sent', application: Application) => void;
	} = $props();

	let busy = $state(false);
	let error = $state('');
	/** The server's question before a "Not sent" it has a doubt about. */
	let doubt = $state('');
	let question = $state<HTMLElement | null>(null);
	let notSent = $state<HTMLElement | null>(null);

	async function say(outcome: 'sent' | 'not_sent', sure = false) {
		if (busy) return;
		busy = true;
		error = '';
		const path = outcome === 'sent' ? 'confirm-submitted' : `not-sent${sure ? '?sure=true' : ''}`;
		try {
			const application = await apiFetch<Application>(`/api/applications/${applicationId}/${path}`, {
				method: 'POST'
			});
			// It stays busy: said once is enough, and the page takes this away.
			onresolved(outcome, application);
		} catch (e) {
			doubt = errorBody(e).can_confirm ? errorText(e) : '';
			if (!doubt) error = errorText(e);
			busy = false;
			await tick();
			(doubt ? question : notSent)?.focus();
		}
	}

	async function back() {
		doubt = '';
		await tick();
		notSent?.focus();
	}

</script>

<div class="min-w-0 space-y-2">
	{#if doubt}
		<div
			bind:this={question}
			tabindex="-1"
			role="alert"
			class="space-y-2.5 rounded-[18px] bg-amber-500/15 p-3.5 text-sm"
		>
			<p class="break-words">{doubt}</p>
			<div class="flex flex-wrap gap-2">
				<Button disabled={busy} onclick={() => say('not_sent', true)}>I looked: not sent</Button>
				<Button disabled={busy} onclick={() => say('sent')}>It was sent</Button>
				<Button kind="quiet" disabled={busy} onclick={back}>Back</Button>
			</div>
		</div>
	{:else}
		<div class="flex flex-wrap items-center gap-2" role="group" aria-label="Did you send {job}?">
			<Button
				disabled={busy}
				onclick={() => say('sent')}
				title="You sent this application on the employer's page"
			>
				Sent
			</Button>
			<Button
				bind:el={notSent}
				disabled={busy}
				onclick={() => say('not_sent')}
				title="It was not sent. Its tab is closed and the job can be prepared again"
			>
				Not sent
			</Button>
		</div>
	{/if}
	{#if error}<p role="alert" class="break-words text-sm text-red-600 dark:text-red-400">{error}</p>{/if}
</div>
