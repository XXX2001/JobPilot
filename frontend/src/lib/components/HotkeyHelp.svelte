<script lang="ts">
	import { helpOpen, activeBindings } from '$lib/utils/hotkeys';
	import { Dialog } from '$lib/components/ui';

	// Group bindings by their group label.
	const grouped = $derived(
		Object.entries(
			($activeBindings ?? []).reduce<Record<string, { key: string; label: string }[]>>(
				(acc, row) => {
					if (!acc[row.group]) acc[row.group] = [];
					acc[row.group].push({ key: row.key, label: row.label });
					return acc;
				},
				{}
			)
		)
	);

	const signs: Record<string, string> = { ArrowLeft: '←', ArrowRight: '→', Enter: '↵' };
</script>

{#if $helpOpen}
	<Dialog title="Keyboard shortcuts" onclose={() => helpOpen.set(false)}>
		<div class="flex flex-col gap-5">
			{#each grouped as [group, bindings] (group)}
				<section>
					<h3 class="mb-1 text-xs font-medium text-muted-foreground">{group === '/queue' ? 'Jobs' : group}</h3>
					<ul>
						{#each bindings as { key, label } (key)}
							<li class="flex min-h-11 items-center justify-between gap-4 text-sm">
								{label}
								<kbd class="grid h-8 min-w-8 flex-none place-items-center rounded-[10px] bg-press px-2 font-sans text-xs font-semibold">
									{signs[key] ?? key}
								</kbd>
							</li>
						{/each}
					</ul>
				</section>
			{/each}
		</div>
	</Dialog>
{/if}
