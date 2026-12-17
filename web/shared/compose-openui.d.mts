export function literal(value: unknown): string
export function blockToOpenUI(block: unknown): string | null
export function composeOpenUI(result: unknown): string
export function splitOpenUIForStream(lang: string): { delta: string; line: number }[]
