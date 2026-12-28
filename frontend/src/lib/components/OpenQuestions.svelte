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
	const field =
		'w-full min-w-0 rounded-md border border-border bg-background px-2.5 py-1.5 text-sm focus:border-primary/50 focus:outline-none disabled:opacity-50';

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
	<div class="rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs">
		<p class="font-medium">Only you answer these, in the tab. JobPilot does not store them.</p>
		<ul class="mt-1 list-disc space-y-0.5 pl-4">
			{#each inTab as question (question.id)}<li class="break-words">{question.question}</li>{/each}
		</ul>
	</div>
{/if}

{#each facts as question (question.id)}
	{@const now = draft(question.id)}
	{@const id = `${uid}-${question.id}`}
	<form
		class="space-y-1.5"
		onsubmit={(e) => {
			e.preventDefault();
			save(question);
		}}
	>
		<label for={id} class="block break-words text-xs font-medium">{question.question}</label>
		<div class="flex gap-2">
			{#if question.options.filter((o) => o.trim()).length}
				<select
					{id}
					class={field}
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
					class={field}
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
			<button
				type="submit"
				disabled={busy !== null}
				aria-label="Save the answer: {question.question}"
				class="border-border hover:bg-accent shrink-0 self-start rounded-md border px-3 py-1.5 text-xs font-medium transition-colors disabled:opacity-50"
			>
				{busy === question.id ? 'Saving…' : 'Save'}
			</button>
		</div>
		{#if errors[question.id]}
			<p role="alert" class="break-words text-xs text-red-600 dark:text-red-400">{errors[question.id]}</p>
		{/if}
		<details
			class="text-xs"
			open={now.open}
			ontoggle={(e) => {
				if (e.currentTarget.open !== now.open) write(question.id, { open: e.currentTarget.open });
			}}
		>
			<summary class="text-muted-foreground hover:text-foreground w-fit cursor-pointer">
				How to store it
			</summary>
			<div class="mt-1.5 grid gap-2 sm:grid-cols-2">
				<label class="space-y-1">
					<span class="text-muted-foreground">Use it again</span>
					<select
						class={field}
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
						class={field}
						value={now.meaning}
						oninput={(e) => write(question.id, { meaning: e.currentTarget.value })}
					/>
				</label>
			</div>
		</details>
	</form>
{/each}

{#if answered.length}
	<div role="status" class="space-y-1 text-xs">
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
