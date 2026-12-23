// The tabs and the search box of Applications: they run in the browser on every
// key press, and the address keeps them, so that Back from a job finds them again.

/** Lower case, without accents, so that "cafe" finds "Café". */
function plain(text: string): string {
  return text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
}

/** Whether a job's text holds every word typed, in any order and as part of a word. */
export function holdsWords(text: string, typed: string): boolean {
  const inside = plain(text);
  return plain(typed)
    .split(/\s+/)
    .every((word) => inside.includes(word));
}

export interface Chosen {
  /** A group's key, or null for all of them. */
  group: string | null;
  words: string;
}

/** The choice in a page's address, "?show=waiting&q=robot". */
export function chosenFrom(params: { get(name: string): string | null }): Chosen {
  return { group: params.get("show"), words: params.get("q") ?? "" };
}

export function chosenQuery({ group, words }: Chosen): string {
  const params = new URLSearchParams();
  if (group !== null) {
    params.set("show", group);
  }
  if (words.trim() !== "") {
    params.set("q", words);
  }
  return params.size > 0 ? `?${params.toString()}` : "";
}
