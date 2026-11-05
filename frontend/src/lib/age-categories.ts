export interface AgeCategoryRule {
  name: string;
  categoryId?: string | null;
  ageMin?: number | null;
  ageMax?: number | null;
}

export interface DateRange {
  from: string | null;
  to: string | null;
}

function parseDate(value: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return null;
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return date.getFullYear() === Number(match[1])
    && date.getMonth() === Number(match[2]) - 1
    && date.getDate() === Number(match[3])
    ? date
    : null;
}

function formatDate(date: Date): string {
  return `${String(date.getDate()).padStart(2, "0")}/${String(date.getMonth() + 1).padStart(2, "0")}/${date.getFullYear()}`;
}

function subtractYears(date: Date, years: number): Date {
  const targetYear = date.getFullYear() - years;
  const lastDay = new Date(targetYear, date.getMonth() + 1, 0).getDate();
  return new Date(targetYear, date.getMonth(), Math.min(date.getDate(), lastDay));
}

function addDays(date: Date, days: number): Date {
  const result = new Date(date);
  result.setDate(result.getDate() + days);
  return result;
}

export function ageOnDate(dateOfBirth: string, eventDate: string): number | null {
  const birth = parseDate(dateOfBirth);
  const event = parseDate(eventDate);
  if (!birth || !event || birth > event || birth > new Date()) return null;
  return event.getFullYear() - birth.getFullYear() - (
    event.getMonth() < birth.getMonth()
    || (event.getMonth() === birth.getMonth() && event.getDate() < birth.getDate()) ? 1 : 0
  );
}

export function hasAgeRule(category: AgeCategoryRule): boolean {
  return category.ageMin != null || category.ageMax != null;
}

/**
 * Convert an age-at-event rule into the inclusive DOB window participants
 * understand. For example, age 14–16 on 31/12/2026 is 01/01/2010–31/12/2012.
 */
export function birthDateRangeForAgeRule(eventDate: string, category: AgeCategoryRule): DateRange | null {
  if (!hasAgeRule(category)) return null;
  const event = parseDate(eventDate);
  if (!event) return null;
  return {
    from: category.ageMax == null ? null : formatDate(addDays(subtractYears(event, category.ageMax + 1), 1)),
    to: category.ageMin == null ? null : formatDate(subtractYears(event, category.ageMin)),
  };
}

export function formatBirthDateRange(eventDate: string, category: AgeCategoryRule): string | null {
  const range = birthDateRangeForAgeRule(eventDate, category);
  if (!range) return null;
  if (range.from && range.to) return `${range.from} to ${range.to}`;
  if (range.from) return `on or after ${range.from}`;
  return `on or before ${range.to}`;
}

export function matchingAgeCategories(
  dateOfBirth: string,
  eventDate: string,
  categories: AgeCategoryRule[],
): AgeCategoryRule[] {
  const age = ageOnDate(dateOfBirth, eventDate);
  if (age == null) return [];
  return categories.filter((category) => hasAgeRule(category)
    && (category.ageMin == null || age >= category.ageMin)
    && (category.ageMax == null || age <= category.ageMax));
}
