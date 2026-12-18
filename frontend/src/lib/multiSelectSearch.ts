export function matchesOptionSearch(option: string, query: string, aliases: string[] = []): boolean {
  const normalizedQuery = query.trim().toLocaleLowerCase();
  return [option, ...aliases].some((term) => term.toLocaleLowerCase().includes(normalizedQuery));
}
