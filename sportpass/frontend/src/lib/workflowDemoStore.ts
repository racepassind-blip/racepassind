export type WorkflowComment = {
  author: string;
  role: string;
  body: string;
  time: string;
};

export type WorkflowStoredVersion = {
  version: string;
  file: string;
  uploaded: string;
  author: string;
  status: string;
  note?: string;
};

export type WorkflowMessage = {
  id: string;
  submission: number;
  title: string;
  message: string;
  author: string;
  time: string;
  status: "Action required" | "Under review" | "Information";
  tone: "rose" | "amber" | "blue";
  audience: string;
  state: "Published" | "Draft";
};

export type WorkflowRegistration = Record<string, string>;

export type SharedSubmissionState = {
  versions: Record<string, WorkflowStoredVersion[]>;
  comments: Record<string, WorkflowComment[]>;
};

const keys = {
  registration: "sportpass_workflow_registration",
  submissions: "sportpass_workflow_submissions",
  messages: "sportpass_workflow_messages",
};

const initialMessages: WorkflowMessage[] = [
  { id: "parts-review", submission: 0, title: "Supplier and material details needed", message: "Please include the supplier name, material grade and manufacturing source in the next version of the fabricated parts list.", author: "FMAE organiser", time: "08 Sep 2026 · 17:05", status: "Action required", tone: "rose", audience: "Apex E-Motorsports", state: "Published" },
  { id: "ses-received", submission: 1, title: "SES received for review", message: "Your Structural Equivalency Spreadsheet and Impact Attenuator Data have been received. The technical review team will respond after checking the workbook.", author: "FMAE organiser", time: "12 Sep 2026 · 10:15", status: "Under review", tone: "amber", audience: "Apex E-Motorsports", state: "Published" },
  { id: "design-window", submission: 2, title: "Submission window is open", message: "The Design Report submission window is open. Please include the complete report, DFMEA, DVP and project plan in one submission.", author: "FMAE organiser", time: "01 Sep 2026 · 09:00", status: "Information", tone: "blue", audience: "All teams", state: "Published" },
];

function read<T>(key: string, fallback: T): T {
  if (typeof window === "undefined") return fallback;
  try {
    const value = JSON.parse(window.sessionStorage.getItem(key) || "null");
    return value === null ? fallback : value as T;
  } catch {
    return fallback;
  }
}

function write<T>(key: string, value: T) {
  if (typeof window === "undefined") return;
  window.sessionStorage.setItem(key, JSON.stringify(value));
}

export function readRegistration() {
  return read<WorkflowRegistration | null>(keys.registration, null);
}

export function writeRegistration(value: WorkflowRegistration) {
  write(keys.registration, value);
}

export function readSubmissionState(fallback: SharedSubmissionState) {
  return read<SharedSubmissionState>(keys.submissions, fallback);
}

export function writeSubmissionState(value: SharedSubmissionState) {
  write(keys.submissions, value);
}

export function readWorkflowMessages() {
  return read<WorkflowMessage[]>(keys.messages, initialMessages);
}

export function writeWorkflowMessages(value: WorkflowMessage[]) {
  write(keys.messages, value);
}
