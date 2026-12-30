const nonInformativeWords = new Set([
  "a", "about", "an", "and", "are", "as", "at", "be", "based", "by", "company",
  "do", "for", "from", "have", "in", "into", "is", "it", "make", "of", "on", "or",
  "our", "provide", "sell", "service", "services", "solution", "solutions", "some",
  "stuff", "the", "their", "there", "thing", "things", "to", "we", "with", "work",
]);

export function informativeIcpWordCount(value: string): number {
  return new Set(
    (value.toLowerCase().match(/[a-z0-9]+/g) || [])
      .filter((word) => word.length > 1 && !nonInformativeWords.has(word)),
  ).size;
}

export function isSubstantiveIcpDescription(value: string): boolean {
  return informativeIcpWordCount(value.trim()) >= 4;
}

export function validateIcpDescriptions(productDescription: string, companyDetails: string): string | null {
  if (!isSubstantiveIcpDescription(productDescription)) {
    return "Add at least four specific words describing what the product does and who it helps.";
  }
  if (!isSubstantiveIcpDescription(companyDetails)) {
    return "Add at least four specific words about your company, market, or customers.";
  }
  return null;
}

export function calculateIcpCompleteness(input: {
  productName: string;
  productDescription: string;
  companyName: string;
  companyDetails: string;
  targetIndustryCount: number;
  subIndustryCount: number;
  countryCount: number;
}): number {
  const filledFields =
    Number(Boolean(input.productName.trim())) +
    Number(isSubstantiveIcpDescription(input.productDescription)) +
    Number(Boolean(input.companyName.trim())) +
    Number(isSubstantiveIcpDescription(input.companyDetails)) +
    Number(input.targetIndustryCount > 0) +
    Number(input.subIndustryCount > 0) +
    Number(input.countryCount > 0);
  return Math.round((filledFields / 7) * 100);
}
