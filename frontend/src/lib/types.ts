export interface BookingView {
  id: string;
  customer_name: string;
  customer_email: string;
  customer_phone: string;
  notes: string;
  preferred_language: string | null;
  booked_by: "receptionist" | "ai";
  booked_by_name: string | null;
  call_id: string | null;
  created_at: string;
}

export interface SlotView {
  id: string;
  date: string;
  start_time: string;
  end_time: string;
  start_at: string;
  end_at: string;
  status: "available" | "booked";
  booking: BookingView | null;
}

export interface PhoneNumber {
  id?: string;
  e164: string;
  label: string;
}

export interface BusinessProfile {
  id: string;
  name: string;
  description: string;
  address: string;
  opening_hours: string;
  services: string;
  timezone: string;
  customer_languages: string[];
}

export interface BusinessSummary {
  id: string;
  name: string;
  customer_languages: string[];
  phone_numbers: PhoneNumber[];
}

export interface BusinessDetail extends BusinessSummary {
  description: string;
  address: string;
  opening_hours: string;
  services: string;
  timezone: string;
}

/** Group slots by their local date, preserving order. */
export function groupByDate(slots: SlotView[]): Array<{ date: string; slots: SlotView[] }> {
  const groups: Array<{ date: string; slots: SlotView[] }> = [];
  for (const slot of slots) {
    const last = groups[groups.length - 1];
    if (last && last.date === slot.date) last.slots.push(slot);
    else groups.push({ date: slot.date, slots: [slot] });
  }
  return groups;
}

export function formatDateHeading(isoDate: string): string {
  const [y, m, d] = isoDate.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-GB", {
    weekday: "long",
    day: "numeric",
    month: "long",
    year: "numeric",
  });
}

// Berlin, Hamburg, Frankfurt, Munich use 2-digit area codes; other areas and mobile prefixes (15x–17x) use 3+.
const TWO_DIGIT_AREA_CODES = new Set(["30", "40", "69", "89"]);

/** UK numbers have 10 national digits: 2x areas (London 20) are 2-4-4, 11x and 1x1 cities (Manchester 161) 3-3-4,
 * mobiles and other areas 4-6. */
function formatUk(national: string): string {
  if (national.length !== 10) return `+44${national}`;
  if (national.startsWith("2")) return `+44 ${national.slice(0, 2)} ${national.slice(2, 6)} ${national.slice(6)}`;
  if (/^1(1\d|\d1)/.test(national)) return `+44 ${national.slice(0, 3)} ${national.slice(3, 6)} ${national.slice(6)}`;
  return `+44 ${national.slice(0, 4)} ${national.slice(4)}`;
}

/** Readable German and UK numbers: +493023125100 -> "+49 30 23125100", +491512345678 -> "+49 151 2345678",
 * +442079460100 -> "+44 20 7946 0100". Other countries stay as stored. */
export function formatPhone(e164: string): string {
  if (/^\+44\d+$/.test(e164)) return formatUk(e164.slice(3));
  if (!/^\+49\d{6,}$/.test(e164)) return e164;
  const national = e164.slice(3);
  const areaLength = TWO_DIGIT_AREA_CODES.has(national.slice(0, 2)) ? 2 : 3;
  return `+49 ${national.slice(0, areaLength)} ${national.slice(areaLength)}`;
}
