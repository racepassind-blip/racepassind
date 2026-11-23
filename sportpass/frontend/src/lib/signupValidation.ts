import { isValidIndianMobile } from "@/lib/phone";

export type SignupMode = "participant" | "organizer";

export const ORGANIZER_ID_PROOF_MAX_BYTES = 2_000_000;
export const ORGANIZER_ID_PROOF_MAX_MB = ORGANIZER_ID_PROOF_MAX_BYTES / 1_000_000;
export const ACCOUNT_PASSWORD_MIN_LENGTH = 8;
export const ACCOUNT_PASSWORD_PATTERN = `(?=.*[a-z])(?=.*[A-Z])(?=.*[0-9])(?=.*[^A-Za-z0-9]).{${ACCOUNT_PASSWORD_MIN_LENGTH},}`;

const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const PASSWORD_PATTERN = new RegExp(`^${ACCOUNT_PASSWORD_PATTERN}$`);
const ORGANIZATION_TYPES = new Set([
  "RUNNING_CLUB",
  "CYCLING_CLUB",
  "TREK_ORGANIZER",
  "BADMINTON_ACADEMY",
  "SPORTS_ACADEMY",
  "OTHER",
]);
const DISCOVERY_SOURCES = new Set(["REFERRAL", "SOCIAL_MEDIA", "SEARCH", "EVENT", "OTHER"]);
const ID_PROOF_TYPES = new Set([
  "PAN",
  "DRIVING_LICENCE",
  "VOTER_ID",
  "PASSPORT",
  "GST",
  "REGISTRATION_CERTIFICATE",
  "ASSOCIATION_ID",
  "OTHER",
]);
const ID_PROOF_MIME_TYPES = new Set(["application/pdf", "image/png", "image/jpeg", "image/webp"]);

export interface SignupFormValues {
  name: string;
  email: string;
  phone: string;
  password: string;
  organizationName: string;
  organizationType: string;
  address: string;
  city: string;
  state: string;
  pincode: string;
  eventHistory: string;
  discoverySource: string;
  idProofType: string;
  idProof: File | null;
  privacyPolicyAccepted: boolean;
}

const invalidLength = (value: string, minimum: number, maximum: number) => {
  const length = value.trim().length;
  return length < minimum || length > maximum;
};

export const validateSignupForm = (form: SignupFormValues, mode: SignupMode): string | null => {
  if (invalidLength(form.name, 2, 120)) return "Your name must be between 2 and 120 characters.";

  const email = form.email.trim();
  if (email.length > 320 || !EMAIL_PATTERN.test(email)) return "Enter a valid email address.";

  if (form.password.length < ACCOUNT_PASSWORD_MIN_LENGTH || form.password.length > 256 || !PASSWORD_PATTERN.test(form.password)) {
    return `Password must be at least ${ACCOUNT_PASSWORD_MIN_LENGTH} characters with upper, lower, number, and symbol.`;
  }

  if (mode === "participant") {
    if (form.phone.trim() && !isValidIndianMobile(form.phone)) return "Enter a valid Indian mobile number.";
  } else {
    if (!isValidIndianMobile(form.phone)) return "A valid phone number is required to onboard as an organizer.";
    if (invalidLength(form.organizationName, 2, 160)) return "Organization name must be between 2 and 160 characters.";
    if (!ORGANIZATION_TYPES.has(form.organizationType)) return "Select a valid organization type.";
    if (!DISCOVERY_SOURCES.has(form.discoverySource)) return "Select how you heard about SportPass.";
    if (invalidLength(form.address, 5, 1000)) return "Address must be between 5 and 1,000 characters.";
    if (invalidLength(form.city, 2, 120)) return "City must be between 2 and 120 characters.";
    if (invalidLength(form.state, 2, 120)) return "State must be between 2 and 120 characters.";
    if (!/^[1-9][0-9]{5}$/.test(form.pincode.trim())) return "PIN code must be six digits and cannot start with zero.";
    if (invalidLength(form.eventHistory, 10, 2000)) return "Tell us about your events in 10 to 2,000 characters.";
    if (!ID_PROOF_TYPES.has(form.idProofType)) return "Select a valid application document type.";
    if (!form.idProof) return "Upload an application document.";
    if (form.idProof.size > ORGANIZER_ID_PROOF_MAX_BYTES) return `ID proof must be ${ORGANIZER_ID_PROOF_MAX_MB} MB or smaller.`;
    if (!ID_PROOF_MIME_TYPES.has(form.idProof.type.toLowerCase())) return "ID proof must be a PDF, PNG, JPG, or WebP file.";
  }

  if (!form.privacyPolicyAccepted) return "Please accept the Privacy Policy to create an account.";
  return null;
};
