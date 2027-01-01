<script lang="ts">
	import type { HTMLButtonAttributes } from 'svelte/elements';

	interface Props extends Omit<HTMLButtonAttributes, 'class' | 'type' | 'role'> {
		on: boolean;
	}
	let { on, ...rest }: Props = $props();
</script>

<!-- 44 px to press round a small track. -->
<button
	type="button"
	role="switch"
	aria-checked={on}
	class="grid h-11 w-14 flex-none place-items-center rounded-pill disabled:opacity-50"
	{...rest}
>
	<span
		class="inline-flex h-7 w-12 items-center rounded-full p-1 transition-colors {on ? 'bg-primary' : 'bg-muted-foreground/40'}"
	>
		<span class="h-5 w-5 rounded-full shadow transition-transform {on ? 'translate-x-5 bg-primary-foreground' : 'bg-white'}"></span>
	</span>
</button>
