/**
 * Scroll to an element and hold it there while the parts above it still load and grow. The first
 * key, press, wheel or touch of the reader ends it, and so does *ms*. Returns the way to stop.
 */
export function keepInView(id: string, content: HTMLElement, ms = 8_000): () => void {
	const scroll = () => document.getElementById(id)?.scrollIntoView({ block: 'start' });
	const observer = new ResizeObserver(scroll);
	const inputs = ['keydown', 'pointerdown', 'wheel', 'touchstart'] as const;
	function stop() {
		clearTimeout(timer);
		observer.disconnect();
		for (const name of inputs) removeEventListener(name, stop);
	}
	const timer = setTimeout(stop, ms);
	for (const name of inputs) addEventListener(name, stop, { passive: true });
	observer.observe(content); // calls back at once, when the open group is on the page
	return stop;
}
