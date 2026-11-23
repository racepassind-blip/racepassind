import { describe, expect, it } from "vitest";
import {
  ACCOUNT_PASSWORD_MIN_LENGTH,
  validateSignupForm,
  type SignupFormValues,
} from "@/lib/signupValidation";

const validOrganizer: SignupFormValues = {
  name: "Suhruth MV",
  email: "suhruth@example.com",
  phone: "+919876543210",
  password: "Aa1!abcd",
  organizationName: "Cycling Club - Mys",
  organizationType: "CYCLING_CLUB",
  address: "2821, V V Mohalla",
  city: "Mysuru",
  state: "Karnataka",
  pincode: "570002",
  eventHistory: "Testing of cycling club events",
  discoverySource: "EVENT",
  idProofType: "PAN",
  idProof: new File(["proof"], "proof.pdf", {type: "application/pdf"}),
  privacyPolicyAccepted: true,
};

describe("signup validation", () => {
  it("accepts an organizer password at the eight-character minimum", () => {
    expect(ACCOUNT_PASSWORD_MIN_LENGTH).toBe(8);
    expect(validateSignupForm(validOrganizer, "organizer")).toBeNull();
  });

  it.each([
    ["email", {email: "not-an-email"}, "valid email"],
    ["password", {password: "Aa1!abc"}, "at least 8 characters"],
    ["phone", {phone: "12345"}, "valid phone"],
    ["organization type", {organizationType: "INVALID"}, "organization type"],
    ["address", {address: "123"}, "Address"],
    ["PIN code", {pincode: "057002"}, "PIN code"],
    ["event history", {eventHistory: "Too short"}, "events"],
  ])("rejects an invalid %s before submission", (_field, override, message) => {
    expect(validateSignupForm({...validOrganizer, ...override}, "organizer")).toContain(message);
  });

  it("rejects an unsupported proof file and missing privacy consent", () => {
    expect(validateSignupForm({...validOrganizer, idProof: new File(["proof"], "proof.txt", {type: "text/plain"})}, "organizer")).toContain("ID proof");
    expect(validateSignupForm({...validOrganizer, privacyPolicyAccepted: false}, "organizer")).toContain("Privacy Policy");
  });

  it("allows participants to omit their optional phone number", () => {
    expect(validateSignupForm({...validOrganizer, phone: ""}, "participant")).toBeNull();
  });
});
