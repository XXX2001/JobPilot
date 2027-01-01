<script lang="ts" module>
	/** What the owner is typing. The page keeps it: a refresh may move the form to another place. */
	export interface Draft {
		value: string;
		answerClass: '' | import('$lib/types/assist').AnswerClass;
		meaning: string;
		open: boolean;
	}
	export type Drafts = Record<number, Draft>;
</script>

<script lang="ts">
	import { apiFetch } from '$lib/api';
	import { Button, Fold } from '$lib/components/ui';
	import type { AnswerClass, OpenAnswerBody, PrepareQuestion } from '$lib/types/assist';
	import { errorText } from '$lib/utils/formModel';

	/** The questions a form left open. Facts are answered and stored here, the others in the tab. */
	let {
		questions,
		drafts,
		onanswered
	}: { questions: PrepareQuestion[]; drafts: Drafts; onanswered: () => void } = $props();

	const uid = $props.id();
	const classes: [AnswerClass, string][] = [
		['fact', 'It stays the same'],
		['changes', 'It can change: ask again after 90 days'],
		['company', 'For this company only'],
		['written', 'A written text']
	];
	let busy = $state<number | null>(null);
	let errors = $state<Record<number, string>>({});
	let answered = $state<{ id: number; question: string; value: string; remembered: boolean }[]>([]);

	const facts = $derived(questions.filter((q) => q.kind === 'fact'));
	const inTab = $derived(questions.filter((q) => q.kind !== 'fact'));

	const draft = (id: number): Draft =>
		drafts[id] ?? { value: '', answerClass: '', meaning: '', open: false };
	const write = (id: number, change: Partial<Draft>) => {
		drafts[id] = { ...draft(id), ...change };
	};

	async function save(question: PrepareQuestion) {
		if (busy !== null) return;
		const { value, answerClass, meaning } = draft(question.id);
		errors[question.id] = '';
		if (!value.trim()) {
			errors[question.id] = 'Enter an answer.';
			return;
		}
		busy = question.id;
		const body: OpenAnswerBody = { value: value.trim(), remember: true };
		if (meaning.trim()) body.meaning = meaning.trim();
		// Only the owner's own choice: naming a class overrides the server's privacy check.
		if (answerClass) body.answer_class = answerClass;
		try {
			const { remembered } = await apiFetch<{ remembered: boolean }>(
				`/api/answers/open/${question.id}`,
				{ method: 'POST', body: JSON.stringify(body) }
			);
			answered = [
				...answered,
				{ id: question.id, question: question.question, value: value.trim(), remembered }
			];
			delete drafts[question.id];
			// The answered field goes away: the keyboard goes on with the next one.
			const next = facts[facts.indexOf(question) + 1];
			if (next) document.getElementById(`${uid}-${next.id}`)?.focus();
			onanswered();
		} catch (e) {
			errors[question.id] = errorText(e);
			// The way out of a conflict, a meaning of its own, is in this part.
			write(question.id, { open: true });
		} finally {
			busy = null;
		}
	}
</script>

{#if inTab.length}
	<div class="rounded-[18px] bg-amber-500/15 px-4 py-3 text-sm">
		<p class="font-semibold">Answer these in the tab. JobPilot does not store them.</p>
		<ul class="mt-1.5 list-disc space-y-1 pl-5">
			{#each inTab as question (question.id)}<li class="break-words">{question.question}</li>{/each}
		</ul>
	</div>
{/if}

{#each facts as question (question.id)}
	{@const now = draft(question.id)}
	{@const id = `${uid}-${question.id}`}
	<form
		class="max-w-xl space-y-1.5"
		onsubmit={(e) => {
			e.preventDefault();
			save(question);
		}}
	>
		<label for={id} class="block break-words text-sm font-medium">{question.question}</label>
		<div class="flex gap-2">
			{#if question.options.filter((o) => o.trim()).length}
				<select
					{id}
					class="field"
					disabled={busy === question.id}
					value={now.value}
					onchange={(e) => write(question.id, { value: e.currentTarget.value })}
				>
					<option value="">Choose</option>
					{#each question.options.filter((o) => o.trim()) as option}
						<option value={option}>{option}</option>
					{/each}
				</select>
			{:else}
				<textarea
					{id}
					rows={now.value.length > 60 ? 4 : 1}
					maxlength="20000"
					class="field"
					readonly={busy === question.id}
					value={now.value}
					oninput={(e) => write(question.id, { value: e.currentTarget.value })}
					onkeydown={(e) => {
						if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
						e.preventDefault();
						save(question);
					}}
				></textarea>
			{/if}
			<Button
				type="submit"
				disabled={busy !== null}
				aria-label="Save the answer: {question.question}"
				class="self-start"
			>
				{busy === question.id ? 'Saving…' : 'Save'}
			</Button>
		</div>
		{#if errors[question.id]}
			<p role="alert" class="break-words text-sm text-red-600 dark:text-red-400">{errors[question.id]}</p>
		{/if}
		<Fold
			label="How to store it"
			bind:open={() => now.open, (open) => open !== draft(question.id).open && write(question.id, { open })}
		>
			<div class="grid gap-5 sm:grid-cols-2">
				<label class="space-y-1">
					<span class="text-muted-foreground">Use it again</span>
					<select
						class="field"
						value={now.answerClass}
						onchange={(e) =>
							write(question.id, { answerClass: e.currentTarget.value as Draft['answerClass'] })}
					>
						<option value="">JobPilot decides</option>
						{#each classes as [value, label]}<option {value}>{label}</option>{/each}
					</select>
				</label>
				<label class="space-y-1">
					<span class="text-muted-foreground">Its own meaning (optional)</span>
					<input
						type="text"
						maxlength="1000"
						placeholder={question.question}
						class="field"
						value={now.meaning}
						oninput={(e) => write(question.id, { meaning: e.currentTarget.value })}
					/>
				</label>
			</div>
		</Fold>
	</form>
{/each}

{#if answered.length}
	<div role="status" class="space-y-1 text-sm">
		{#each answered as item (item.id)}
			<p class="break-words">
				<span class="text-muted-foreground">{item.question}</span>
				{item.value}
				{#if item.remembered}<span class="text-green-600 dark:text-green-400"> · stored</span>
				{:else}<span class="text-amber-600 dark:text-amber-400"> · not stored: it looks like a private matter</span>{/if}
			</p>
		{/each}
		<p class="text-muted-foreground">
			This form does not get what you save here. Type it in the tab{answered.some((a) => a.remembered)
				? ', or press Not sent and prepare the job again'
				: ''}.
		</p>
	</div>
{/if}
