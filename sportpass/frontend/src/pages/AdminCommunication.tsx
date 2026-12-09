import { useEffect, useState } from "react";
import { Bot, MessageSquare, RefreshCw, Save, Send, ShieldCheck } from "lucide-react";
import { Link } from "react-router-dom";

import { AdminDashboardLayout } from "@/components/AdminDashboardLayout";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/sonner";
import { apiRequest } from "@/lib/api";

type ProviderId = "ses" | "resend";
type TestState = { status: "idle" | "sending" | "success" | "error"; message: string };

interface CommunicationSettings {
  channel: string;
  enabled: boolean;
  sender_name: string;
  email_provider_primary: ProviderId;
  email_provider_secondary: ProviderId | "";
  email_providers: Array<{ id: ProviderId; label: string; secrets_managed_by: string }>;
  whatsapp_enabled: boolean;
  whatsapp_test_recipient: string;
}

interface ProviderCredentialReadiness {
  secret_name: string;
  provisioned: boolean;
  configured: boolean;
  fields: Record<string, boolean>;
}

interface ProviderCredentialStatus {
  config: ProviderCredentialReadiness;
  resend: ProviderCredentialReadiness;
  whatsapp: ProviderCredentialReadiness;
}

interface AiLoadTestResult {
  status: "idle" | "queued" | "running" | "cooldown" | "completed" | "failed";
  stage: number;
  stageTotal: number;
  completed: number;
  total: number;
  successes: number;
  failures: number;
  stages?: Array<{ stage: number; concurrency: number; requests: number; successes: number; failures: number; average: number | null; maximum: number | null; p95: number | null; tokensPerSecond: number | null }>;
  totalDuration?: number | null;
  recommendation?: string | null;
  error?: string | null;
}

const emptyTestState = (): TestState => ({ status: "idle", message: "" });

const AdminCommunication = () => {
  const [settings, setSettings] = useState<CommunicationSettings | null>(null);
  const [credentialStatus, setCredentialStatus] = useState<ProviderCredentialStatus | null>(null);
  const [credentialForm, setCredentialForm] = useState({ fromEmail: "", replyToEmail: "", resendApiKey: "", resendFromEmail: "", whatsappAccessToken: "", whatsappPhoneNumberId: "", whatsappGraphApiVersion: "", whatsappTestTemplateName: "", whatsappTicketTemplateLanguage: "", whatsappTicketTemplateName: "", whatsappTicketTemplateVariableName: "", whatsappWebhookVerifyToken: "", whatsappBusinessAccountId: "", whatsappAppSecret: "" });
  const [clearCredential, setClearCredential] = useState({ fromEmail: false, replyToEmail: false, resendApiKey: false, resendFromEmail: false, whatsappAccessToken: false, whatsappPhoneNumberId: false, whatsappGraphApiVersion: false, whatsappTestTemplateName: false, whatsappTicketTemplateLanguage: false, whatsappTicketTemplateName: false, whatsappTicketTemplateVariableName: false, whatsappWebhookVerifyToken: false, whatsappBusinessAccountId: false, whatsappAppSecret: false });
  const [savingCredentials, setSavingCredentials] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [testRecipient, setTestRecipient] = useState("");
  const [emailTests, setEmailTests] = useState<Record<ProviderId, TestState>>({ ses: emptyTestState(), resend: emptyTestState() });
  const [whatsappTest, setWhatsappTest] = useState<TestState>(emptyTestState());
  const [testingAi, setTestingAi] = useState(false);
  const [aiResult, setAiResult] = useState<{ success: boolean; response?: string; modelAvailable?: boolean; totalDuration?: number; modelLoadDuration?: number | null; detail?: string } | null>(null);
  const [aiLoadTest, setAiLoadTest] = useState<AiLoadTestResult | null>(null);
  const [startingLoadTest, setStartingLoadTest] = useState(false);

  const loadSettings = async () => {
    setLoading(true);
    setError(null);
    try {
      const [response, readiness] = await Promise.all([
        apiRequest<CommunicationSettings>("/admin/communication"),
        apiRequest<ProviderCredentialStatus>("/admin/communication/provider-credentials"),
      ]);
      setSettings(response);
      setCredentialStatus(readiness);
      setTestRecipient("");
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "Could not load communication settings.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { void loadSettings(); }, []);

  const updateSetting = <K extends keyof CommunicationSettings>(key: K, value: CommunicationSettings[K]) => {
    setSettings((previous) => previous ? { ...previous, [key]: value } : previous);
    setEmailTests({ ses: emptyTestState(), resend: emptyTestState() });
    setWhatsappTest(emptyTestState());
  };

  const handleSave = async () => {
    if (!settings) return;
    setSaving(true);
    try {
      const updated = await apiRequest<CommunicationSettings>("/admin/communication", {
        method: "PUT",
        body: JSON.stringify({
          enabled: settings.enabled,
          sender_name: settings.sender_name,
          email_provider_primary: settings.email_provider_primary,
          email_provider_secondary: settings.email_provider_secondary,
          whatsapp_enabled: settings.whatsapp_enabled,
          whatsapp_test_recipient: settings.whatsapp_test_recipient,
        }),
      });
      setSettings(updated);
      toast.success("Communication settings saved");
    } catch (saveError) {
      toast.error(saveError instanceof Error ? saveError.message : "Could not save communication settings.");
    } finally {
      setSaving(false);
    }
  };

  const handleSendEmailTest = async (provider: ProviderId) => {
    if (!testRecipient) {
      toast.error("Enter a recipient email address first");
      return;
    }
    setEmailTests((previous) => ({ ...previous, [provider]: { status: "sending", message: "Queueing test…" } }));
    try {
      const response = await apiRequest<{ success: boolean; message: string }>("/admin/communication/test-email", {
        method: "POST",
        body: JSON.stringify({ recipient_email: testRecipient, provider }),
        timeoutMs: 20_000,
      });
      setEmailTests((previous) => ({ ...previous, [provider]: { status: response.success ? "success" : "error", message: response.message } }));
    } catch (testError) {
      setEmailTests((previous) => ({ ...previous, [provider]: { status: "error", message: testError instanceof Error ? testError.message : "Email test failed." } }));
    }
  };

  const handleSaveCredentials = async () => {
    setSavingCredentials(true);
    try {
      const response = await apiRequest<ProviderCredentialStatus>("/admin/communication/provider-credentials", {
        method: "PUT",
        body: JSON.stringify({
          ...(settings?.sender_name ? { sender_name: settings.sender_name } : {}),
          ...(credentialForm.fromEmail ? { from_email: credentialForm.fromEmail } : {}),
          ...(credentialForm.replyToEmail ? { reply_to_email: credentialForm.replyToEmail } : {}),
          ...(credentialForm.resendApiKey ? { resend_api_key: credentialForm.resendApiKey } : {}),
          ...(credentialForm.resendFromEmail ? { resend_from_email: credentialForm.resendFromEmail } : {}),
          ...(credentialForm.whatsappAccessToken ? { whatsapp_access_token: credentialForm.whatsappAccessToken } : {}),
          ...(credentialForm.whatsappPhoneNumberId ? { whatsapp_phone_number_id: credentialForm.whatsappPhoneNumberId } : {}),
          ...(credentialForm.whatsappGraphApiVersion ? { whatsapp_graph_api_version: credentialForm.whatsappGraphApiVersion } : {}),
          ...(credentialForm.whatsappTestTemplateName ? { whatsapp_test_template_name: credentialForm.whatsappTestTemplateName } : {}),
          ...(credentialForm.whatsappTicketTemplateLanguage ? { whatsapp_ticket_template_language: credentialForm.whatsappTicketTemplateLanguage } : {}),
          ...(credentialForm.whatsappTicketTemplateName ? { whatsapp_ticket_template_name: credentialForm.whatsappTicketTemplateName } : {}),
          ...(credentialForm.whatsappTicketTemplateVariableName ? { whatsapp_ticket_template_variable_name: credentialForm.whatsappTicketTemplateVariableName } : {}),
          ...(credentialForm.whatsappWebhookVerifyToken ? { whatsapp_webhook_verify_token: credentialForm.whatsappWebhookVerifyToken } : {}),
          ...(credentialForm.whatsappBusinessAccountId ? { whatsapp_business_account_id: credentialForm.whatsappBusinessAccountId } : {}),
          ...(credentialForm.whatsappAppSecret ? { whatsapp_app_secret: credentialForm.whatsappAppSecret } : {}),
          ...(clearCredential.fromEmail ? { clear_from_email: true } : {}),
          ...(clearCredential.replyToEmail ? { clear_reply_to_email: true } : {}),
          ...(clearCredential.resendApiKey ? { clear_resend_api_key: true } : {}),
          ...(clearCredential.resendFromEmail ? { clear_resend_from_email: true } : {}),
          ...(clearCredential.whatsappAccessToken ? { clear_whatsapp_access_token: true } : {}),
          ...(clearCredential.whatsappPhoneNumberId ? { clear_whatsapp_phone_number_id: true } : {}),
          ...(clearCredential.whatsappGraphApiVersion ? { clear_whatsapp_graph_api_version: true } : {}),
          ...(clearCredential.whatsappTestTemplateName ? { clear_whatsapp_test_template_name: true } : {}),
          ...(clearCredential.whatsappTicketTemplateLanguage ? { clear_whatsapp_ticket_template_language: true } : {}),
          ...(clearCredential.whatsappTicketTemplateName ? { clear_whatsapp_ticket_template_name: true } : {}),
          ...(clearCredential.whatsappTicketTemplateVariableName ? { clear_whatsapp_ticket_template_variable_name: true } : {}),
          ...(clearCredential.whatsappWebhookVerifyToken ? { clear_whatsapp_webhook_verify_token: true } : {}),
          ...(clearCredential.whatsappBusinessAccountId ? { clear_whatsapp_business_account_id: true } : {}),
          ...(clearCredential.whatsappAppSecret ? { clear_whatsapp_app_secret: true } : {}),
        }),
      });
      setCredentialStatus(response);
      setCredentialForm({ fromEmail: "", replyToEmail: "", resendApiKey: "", resendFromEmail: "", whatsappAccessToken: "", whatsappPhoneNumberId: "", whatsappGraphApiVersion: "", whatsappTestTemplateName: "", whatsappTicketTemplateLanguage: "", whatsappTicketTemplateName: "", whatsappTicketTemplateVariableName: "", whatsappWebhookVerifyToken: "", whatsappBusinessAccountId: "", whatsappAppSecret: "" });
      setClearCredential({ fromEmail: false, replyToEmail: false, resendApiKey: false, resendFromEmail: false, whatsappAccessToken: false, whatsappPhoneNumberId: false, whatsappGraphApiVersion: false, whatsappTestTemplateName: false, whatsappTicketTemplateLanguage: false, whatsappTicketTemplateName: false, whatsappTicketTemplateVariableName: false, whatsappWebhookVerifyToken: false, whatsappBusinessAccountId: false, whatsappAppSecret: false });
      toast.success("Provider credentials saved securely in AWS Secrets Manager");
    } catch (saveError) {
      toast.error(saveError instanceof Error ? saveError.message : "Could not save provider credentials.");
    } finally {
      setSavingCredentials(false);
    }
  };

  const handleSendWhatsAppTest = async () => {
    if (!settings?.whatsapp_test_recipient || !credentialStatus?.whatsapp.fields.WHATSAPP_TEST_TEMPLATE_NAME) {
      toast.error("Save a WhatsApp recipient and test template name first");
      return;
    }
    setWhatsappTest({ status: "sending", message: "Queueing WhatsApp test…" });
    try {
      const response = await apiRequest<{ success: boolean; message: string }>("/admin/communication/test-whatsapp", {
        method: "POST",
        body: JSON.stringify({ recipient_phone: settings.whatsapp_test_recipient }),
        timeoutMs: 20_000,
      });
      setWhatsappTest({ status: response.success ? "success" : "error", message: response.message });
    } catch (testError) {
      setWhatsappTest({ status: "error", message: testError instanceof Error ? testError.message : "WhatsApp test failed." });
    }
  };

  const handleTestAi = async () => {
    setTestingAi(true);
    setAiResult(null);
    try {
      setAiResult(await apiRequest<{ success: boolean; response?: string; modelAvailable?: boolean; totalDuration?: number; modelLoadDuration?: number | null; detail?: string }>("/admin/communication/test-ai", { method: "POST", timeoutMs: 210_000 }));
    } catch (aiError) {
      setAiResult({ success: false, detail: aiError instanceof Error ? aiError.message : "AI connectivity test failed." });
    } finally {
      setTestingAi(false);
    }
  };

  const pollAiLoadTest = async () => {
    try {
      const result = await apiRequest<AiLoadTestResult>("/admin/communication/load-test-ai");
      setAiLoadTest(result);
      if (["queued", "running", "cooldown"].includes(result.status)) window.setTimeout(() => void pollAiLoadTest(), 1500);
    } catch (loadError) {
      setAiLoadTest((previous) => previous ? { ...previous, status: "failed", error: loadError instanceof Error ? loadError.message : "Could not read load-test progress." } : null);
    }
  };

  const handleStartAiLoadTest = async () => {
    if (!window.confirm("This will temporarily put controlled load on the home AI server. Start the load test?")) return;
    setStartingLoadTest(true);
    try {
      const result = await apiRequest<AiLoadTestResult>("/admin/communication/load-test-ai", { method: "POST", timeoutMs: 15_000 });
      setAiLoadTest(result);
      window.setTimeout(() => void pollAiLoadTest(), 500);
    } catch (loadError) {
      setAiLoadTest({ status: "failed", stage: 0, stageTotal: 3, completed: 0, total: 17, successes: 0, failures: 0, error: loadError instanceof Error ? loadError.message : "Could not start load test." });
    } finally {
      setStartingLoadTest(false);
    }
  };

  if (loading && !settings) return <AdminDashboardLayout><div className="mx-auto max-w-4xl px-4 py-10"><Card><CardContent className="p-6 text-sm text-muted-foreground">Loading communication settings…</CardContent></Card></div></AdminDashboardLayout>;

  return <AdminDashboardLayout>
    <div className="mx-auto max-w-5xl space-y-6 px-4 py-8 sm:px-6 lg:px-8 lg:py-10">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <div className="mb-2 flex items-center gap-2 text-sm text-muted-foreground"><ShieldCheck className="h-4 w-4" />Admin-only settings</div>
          <div className="flex flex-wrap items-center gap-3"><h1 className="text-3xl font-extrabold tracking-tight">Communication settings</h1>{settings && <Badge variant={settings.enabled ? "default" : "secondary"}>{settings.enabled ? "Email enabled" : "Email paused"}</Badge>}</div>
          <p className="mt-2 max-w-3xl text-muted-foreground">Choose the V2 primary and fallback email providers, test each one independently, and configure the WhatsApp delivery details used by the shared Notifications service.</p>
        </div>
        <div className="flex flex-wrap gap-2"><Button asChild variant="outline"><Link to="/admin/notifications">Review unknown notifications</Link></Button><Button variant="outline" onClick={() => void loadSettings()} disabled={loading} className="gap-2"><RefreshCw className="h-4 w-4" />{loading ? "Loading…" : "Refresh"}</Button></div>
      </div>

      {error ? <Card><CardContent className="space-y-4 p-6"><p role="alert" className="text-sm text-destructive">{error}</p><Button onClick={() => void loadSettings()}>Try again</Button></CardContent></Card> : settings && <>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-xl border bg-card p-4 shadow-sm"><p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Email primary</p><p className="mt-1 font-semibold">{settings.email_provider_primary === "ses" ? "Amazon SES" : "Resend"}</p><p className="mt-1 text-xs text-muted-foreground">Used first for new jobs</p></div>
          <div className="rounded-xl border bg-card p-4 shadow-sm"><p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Email secondary</p><p className="mt-1 font-semibold">{settings.email_provider_secondary ? settings.email_provider_secondary === "ses" ? "Amazon SES" : "Resend" : "Not selected"}</p><p className="mt-1 text-xs text-muted-foreground">Safe fallback after a definite failure</p></div>
          <div className="rounded-xl border bg-card p-4 shadow-sm"><p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">WhatsApp</p><p className="mt-1 font-semibold">{settings.whatsapp_enabled ? "Enabled" : "Paused"}</p><p className="mt-1 text-xs text-muted-foreground">Meta template delivery</p></div>
          <div className="rounded-xl border border-amber-200 bg-amber-50/50 p-4 shadow-sm"><p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Secrets</p><p className="mt-1 font-semibold">Notifications service</p><p className="mt-1 text-xs text-muted-foreground">API keys never appear here</p></div>
        </div>

        {credentialStatus && <Card>
          <CardHeader><CardTitle>Secure provider credentials</CardTitle><CardDescription>Enter credentials here once. The admin API writes them directly to AWS Secrets Manager; they are never returned to this page, stored in the browser, or logged.</CardDescription></CardHeader>
          <CardContent className="space-y-6">
            <div className="grid gap-4 md:grid-cols-3">
              <div className="rounded-lg border p-4"><p className="font-semibold">Amazon SES</p><p className={`mt-1 text-xs ${credentialStatus.config.configured ? "text-emerald-700" : "text-amber-700"}`}>{credentialStatus.config.configured ? "Sender configured" : credentialStatus.config.provisioned ? "Sender address still required" : "Secret not provisioned"}</p></div>
              <div className="rounded-lg border p-4"><p className="font-semibold">Resend</p><p className={`mt-1 text-xs ${credentialStatus.resend.configured ? "text-emerald-700" : "text-amber-700"}`}>{credentialStatus.resend.configured ? "API key and from address configured" : credentialStatus.resend.provisioned ? "API key or from address missing" : "Secret not provisioned"}</p></div>
              <div className="rounded-lg border p-4"><p className="font-semibold">WhatsApp Cloud API</p><p className={`mt-1 text-xs ${credentialStatus.whatsapp.configured ? "text-emerald-700" : "text-amber-700"}`}>{credentialStatus.whatsapp.configured ? "Token and phone configuration ready" : credentialStatus.whatsapp.provisioned ? "Token or phone configuration missing" : "Secret not provisioned"}</p></div>
            </div>
            <div className="grid gap-4 lg:grid-cols-2">
              <div className="space-y-4 rounded-lg border p-4">
                <div><p className="font-semibold">Amazon SES configuration</p><p className="mt-1 text-xs text-muted-foreground">Used only when SES is selected. The sender must be verified in SES.</p></div>
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-2"><Label htmlFor="notification-from-email">SES sender email</Label><Input id="notification-from-email" type="email" value={credentialForm.fromEmail} onChange={(event) => setCredentialForm((previous) => ({ ...previous, fromEmail: event.target.value }))} placeholder="notifications@example.com" />{credentialStatus.config.fields.NOTIFICATION_FROM_EMAIL && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.fromEmail} onChange={(event) => setClearCredential((previous) => ({ ...previous, fromEmail: event.target.checked }))} />Clear stored sender</label>}</div>
                  <div className="space-y-2"><Label htmlFor="notification-reply-email">Reply-to email (optional)</Label><Input id="notification-reply-email" type="email" value={credentialForm.replyToEmail} onChange={(event) => setCredentialForm((previous) => ({ ...previous, replyToEmail: event.target.value }))} placeholder="support@example.com" />{credentialStatus.config.fields.NOTIFICATION_REPLY_TO_EMAIL && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.replyToEmail} onChange={(event) => setClearCredential((previous) => ({ ...previous, replyToEmail: event.target.checked }))} />Clear stored reply-to</label>}</div>
                </div>
              </div>
              <div className="space-y-4 rounded-lg border p-4">
                <div><p className="font-semibold">Resend configuration</p><p className="mt-1 text-xs text-muted-foreground">V1-compatible fields. The `from` value may be `SportPass &lt;notifications@example.com&gt;`.</p></div>
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-2"><Label htmlFor="resend-from-email">Resend from email</Label><Input id="resend-from-email" type="text" value={credentialForm.resendFromEmail} onChange={(event) => setCredentialForm((previous) => ({ ...previous, resendFromEmail: event.target.value }))} placeholder="SportPass &lt;notifications@example.com&gt;" />{credentialStatus.resend.fields.RESEND_FROM_EMAIL && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.resendFromEmail} onChange={(event) => setClearCredential((previous) => ({ ...previous, resendFromEmail: event.target.checked }))} />Clear stored from address</label>}</div>
                  <div className="space-y-2"><Label htmlFor="resend-api-key">Resend API key</Label><Input id="resend-api-key" type="password" autoComplete="new-password" value={credentialForm.resendApiKey} onChange={(event) => setCredentialForm((previous) => ({ ...previous, resendApiKey: event.target.value }))} placeholder={credentialStatus.resend.configured ? "Configured — enter only to replace" : "re_…"} />{credentialStatus.resend.fields.RESEND_API_KEY && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.resendApiKey} onChange={(event) => setClearCredential((previous) => ({ ...previous, resendApiKey: event.target.checked }))} />Clear stored key</label>}</div>
                </div>
              </div>
            </div>
            <div className="grid gap-4 md:grid-cols-4">
              <div className="space-y-2"><Label htmlFor="whatsapp-token">WhatsApp access token</Label><Input id="whatsapp-token" type="password" autoComplete="new-password" value={credentialForm.whatsappAccessToken} onChange={(event) => setCredentialForm((previous) => ({ ...previous, whatsappAccessToken: event.target.value }))} placeholder={credentialStatus.whatsapp.configured ? "Configured — enter only to replace" : "Meta access token"} />{credentialStatus.whatsapp.fields.WHATSAPP_ACCESS_TOKEN && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.whatsappAccessToken} onChange={(event) => setClearCredential((previous) => ({ ...previous, whatsappAccessToken: event.target.checked }))} />Clear stored token</label>}</div>
              <div className="space-y-2"><Label htmlFor="whatsapp-phone-number-id">WhatsApp phone number ID</Label><Input id="whatsapp-phone-number-id" value={credentialForm.whatsappPhoneNumberId} onChange={(event) => setCredentialForm((previous) => ({ ...previous, whatsappPhoneNumberId: event.target.value }))} placeholder="Meta phone number ID" />{credentialStatus.whatsapp.fields.WHATSAPP_PHONE_NUMBER_ID && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.whatsappPhoneNumberId} onChange={(event) => setClearCredential((previous) => ({ ...previous, whatsappPhoneNumberId: event.target.checked }))} />Clear stored phone ID</label>}</div>
              <div className="space-y-2"><Label htmlFor="whatsapp-graph-api-version">WhatsApp Graph API version</Label><Input id="whatsapp-graph-api-version" value={credentialForm.whatsappGraphApiVersion} onChange={(event) => setCredentialForm((previous) => ({ ...previous, whatsappGraphApiVersion: event.target.value }))} placeholder="v23.0" />{credentialStatus.whatsapp.fields.WHATSAPP_GRAPH_API_VERSION && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.whatsappGraphApiVersion} onChange={(event) => setClearCredential((previous) => ({ ...previous, whatsappGraphApiVersion: event.target.checked }))} />Clear stored version</label>}</div>
              <div className="space-y-2"><Label htmlFor="whatsapp-business-account-id">Business account ID</Label><Input id="whatsapp-business-account-id" value={credentialForm.whatsappBusinessAccountId} onChange={(event) => setCredentialForm((previous) => ({ ...previous, whatsappBusinessAccountId: event.target.value }))} placeholder="Meta business account ID" />{credentialStatus.whatsapp.fields.WHATSAPP_BUSINESS_ACCOUNT_ID && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.whatsappBusinessAccountId} onChange={(event) => setClearCredential((previous) => ({ ...previous, whatsappBusinessAccountId: event.target.checked }))} />Clear stored business ID</label>}</div>
            </div>
            <div className="grid gap-4 lg:grid-cols-2">
              <div className="space-y-4 rounded-lg border p-4">
                <div><p className="font-semibold">WhatsApp template configuration</p><p className="mt-1 text-xs text-muted-foreground">These values are loaded by V2 delivery workers from Secrets Manager. Template names must already be approved in Meta.</p></div>
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-2"><Label htmlFor="whatsapp-test-template-name">Test template name</Label><Input id="whatsapp-test-template-name" value={credentialForm.whatsappTestTemplateName} onChange={(event) => setCredentialForm((previous) => ({ ...previous, whatsappTestTemplateName: event.target.value }))} placeholder="3p_direct_integration_test_template" />{credentialStatus.whatsapp.fields.WHATSAPP_TEST_TEMPLATE_NAME && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.whatsappTestTemplateName} onChange={(event) => setClearCredential((previous) => ({ ...previous, whatsappTestTemplateName: event.target.checked }))} />Clear stored test template</label>}</div>
                  <div className="space-y-2"><Label htmlFor="whatsapp-ticket-template-name">Ticket template name</Label><Input id="whatsapp-ticket-template-name" value={credentialForm.whatsappTicketTemplateName} onChange={(event) => setCredentialForm((previous) => ({ ...previous, whatsappTicketTemplateName: event.target.value }))} placeholder="sportpass_ticket" />{credentialStatus.whatsapp.fields.WHATSAPP_TICKET_TEMPLATE_NAME && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.whatsappTicketTemplateName} onChange={(event) => setClearCredential((previous) => ({ ...previous, whatsappTicketTemplateName: event.target.checked }))} />Clear stored ticket template</label>}</div>
                  <div className="space-y-2"><Label htmlFor="whatsapp-ticket-template-language">Ticket template language</Label><Input id="whatsapp-ticket-template-language" value={credentialForm.whatsappTicketTemplateLanguage} onChange={(event) => setCredentialForm((previous) => ({ ...previous, whatsappTicketTemplateLanguage: event.target.value }))} placeholder="en_US" />{credentialStatus.whatsapp.fields.WHATSAPP_TICKET_TEMPLATE_LANGUAGE && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.whatsappTicketTemplateLanguage} onChange={(event) => setClearCredential((previous) => ({ ...previous, whatsappTicketTemplateLanguage: event.target.checked }))} />Clear stored language</label>}</div>
                  <div className="space-y-2"><Label htmlFor="whatsapp-ticket-template-variable">Ticket variable name</Label><Input id="whatsapp-ticket-template-variable" value={credentialForm.whatsappTicketTemplateVariableName} onChange={(event) => setCredentialForm((previous) => ({ ...previous, whatsappTicketTemplateVariableName: event.target.value }))} placeholder="registration_ref" />{credentialStatus.whatsapp.fields.WHATSAPP_TICKET_TEMPLATE_VARIABLE_NAME && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.whatsappTicketTemplateVariableName} onChange={(event) => setClearCredential((previous) => ({ ...previous, whatsappTicketTemplateVariableName: event.target.checked }))} />Clear stored variable</label>}</div>
                </div>
              </div>
              <div className="space-y-4 rounded-lg border p-4">
                <div><p className="font-semibold">WhatsApp webhook configuration</p><p className="mt-1 text-xs text-muted-foreground">Used to verify Meta callbacks when the V2 webhook endpoint is enabled. Values are never returned to the browser.</p></div>
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-2"><Label htmlFor="whatsapp-webhook-verify-token">Webhook verify token</Label><Input id="whatsapp-webhook-verify-token" type="password" autoComplete="new-password" value={credentialForm.whatsappWebhookVerifyToken} onChange={(event) => setCredentialForm((previous) => ({ ...previous, whatsappWebhookVerifyToken: event.target.value }))} placeholder={credentialStatus.whatsapp.configured ? "Configured — enter only to replace" : "Meta verify token"} />{credentialStatus.whatsapp.fields.WHATSAPP_WEBHOOK_VERIFY_TOKEN && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.whatsappWebhookVerifyToken} onChange={(event) => setClearCredential((previous) => ({ ...previous, whatsappWebhookVerifyToken: event.target.checked }))} />Clear stored verify token</label>}</div>
                  <div className="space-y-2"><Label htmlFor="whatsapp-app-secret">App secret</Label><Input id="whatsapp-app-secret" type="password" autoComplete="new-password" value={credentialForm.whatsappAppSecret} onChange={(event) => setCredentialForm((previous) => ({ ...previous, whatsappAppSecret: event.target.value }))} placeholder={credentialStatus.whatsapp.configured ? "Configured — enter only to replace" : "Meta app secret"} />{credentialStatus.whatsapp.fields.WHATSAPP_APP_SECRET && <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={clearCredential.whatsappAppSecret} onChange={(event) => setClearCredential((previous) => ({ ...previous, whatsappAppSecret: event.target.checked }))} />Clear stored app secret</label>}</div>
                </div>
              </div>
            </div>
          </CardContent>
          <CardFooter className="justify-between border-t bg-muted/30 px-6 py-4"><p className="text-xs text-muted-foreground">Saving replaces only fields you enter or explicitly clear.</p><Button onClick={() => void handleSaveCredentials()} disabled={savingCredentials} className="gap-2"><Save className="h-4 w-4" />{savingCredentials ? "Saving securely…" : "Save credentials"}</Button></CardFooter>
        </Card>}

        <Card>
          <CardHeader><div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between"><div><CardTitle>Email providers</CardTitle><CardDescription className="mt-1">Select the provider order for transactional email. If the primary provider gives a definite rejection or unavailable response, V2 tries the secondary provider. Ambiguous sends are never duplicated.</CardDescription></div><div className="flex items-center gap-2"><Switch id="email-enabled" checked={settings.enabled} onCheckedChange={(checked) => updateSetting("enabled", checked)} /><Label htmlFor="email-enabled" className="font-normal">Enable email</Label></div></div></CardHeader>
          <CardContent className="space-y-5">
            <div className="grid gap-4 md:grid-cols-3"><div className="space-y-2"><Label htmlFor="sender-name">Sender name</Label><Input id="sender-name" value={settings.sender_name} onChange={(event) => updateSetting("sender_name", event.target.value)} placeholder="SportPass India" /></div><div className="space-y-2"><Label htmlFor="email-primary">Primary provider</Label><select id="email-primary" value={settings.email_provider_primary} onChange={(event) => updateSetting("email_provider_primary", event.target.value as ProviderId)} className="flex h-10 w-full rounded-md border bg-background px-3 text-sm"><option value="ses">Amazon SES</option><option value="resend">Resend</option></select></div><div className="space-y-2"><Label htmlFor="email-secondary">Secondary provider</Label><select id="email-secondary" value={settings.email_provider_secondary} onChange={(event) => updateSetting("email_provider_secondary", event.target.value as ProviderId | "")} className="flex h-10 w-full rounded-md border bg-background px-3 text-sm"><option value="">No fallback</option><option value="ses">Amazon SES</option><option value="resend">Resend</option></select></div></div>
            <div className="rounded-lg bg-muted/30 p-4 text-sm"><p className="font-medium">Provider credentials</p><p className="mt-1 text-muted-foreground">SES and Resend credentials stay in AWS Secrets Manager and are read only by the V2 Notifications service. SES uses its sender field; Resend uses its separate API key and from address.</p></div>
            <div className="space-y-2"><Label htmlFor="test-recipient">Test recipient email</Label><Input id="test-recipient" type="email" value={testRecipient} onChange={(event) => setTestRecipient(event.target.value)} placeholder="you@example.com" /><p className="text-xs text-muted-foreground">Each button below sends through exactly that provider.</p></div>
            <div className="grid gap-3 sm:grid-cols-2">{(["ses", "resend"] as ProviderId[]).map((provider) => { const result = emailTests[provider]; const label = provider === "ses" ? "Amazon SES" : "Resend"; const selected = settings.email_provider_primary === provider || settings.email_provider_secondary === provider; const configured = provider === "ses" ? credentialStatus?.config.configured : credentialStatus?.resend.configured; return <div key={provider} className="rounded-xl border p-4"><div className="flex items-center justify-between gap-3"><div><p className="font-semibold">{label}</p><p className="text-xs text-muted-foreground">{settings.email_provider_primary === provider ? "Primary" : settings.email_provider_secondary === provider ? "Secondary" : "Available provider"} · {configured ? "Configured" : "Needs credentials"}</p></div><Button variant="outline" onClick={() => void handleSendEmailTest(provider)} disabled={result.status === "sending" || !testRecipient || !selected || !configured} className="gap-2">{result.status === "sending" ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}Test {provider === "ses" ? "SES" : "Resend"}</Button></div>{result.status !== "idle" && <p className={`mt-3 text-xs ${result.status === "success" ? "text-emerald-700" : result.status === "error" ? "text-destructive" : "text-muted-foreground"}`}>{result.message}</p>}</div>; })}</div>
          </CardContent>
          <CardFooter className="justify-between border-t bg-muted/30 px-6 py-4"><p className="text-xs text-muted-foreground">Save provider order before sending production notifications.</p><Button onClick={() => void handleSave()} disabled={saving} className="gap-2"><Save className="h-4 w-4" />{saving ? "Saving…" : "Save email settings"}</Button></CardFooter>
        </Card>

        <Card>
          <CardHeader><div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between"><div><CardTitle className="flex items-center gap-2"><MessageSquare className="h-5 w-5" />WhatsApp</CardTitle><CardDescription className="mt-1">Configure the Meta WhatsApp template used for the admin connectivity test. Business credentials remain in the shared Notifications service.</CardDescription></div><div className="flex items-center gap-2"><Switch id="whatsapp-enabled" checked={settings.whatsapp_enabled} onCheckedChange={(checked) => updateSetting("whatsapp_enabled", checked)} /><Label htmlFor="whatsapp-enabled" className="font-normal">Enable WhatsApp</Label></div></div></CardHeader>
          <CardContent className="space-y-5"><div className="grid gap-4 md:grid-cols-2"><div className="space-y-2"><Label htmlFor="whatsapp-recipient">Test recipient</Label><Input id="whatsapp-recipient" value={settings.whatsapp_test_recipient} onChange={(event) => updateSetting("whatsapp_test_recipient", event.target.value)} placeholder="+919876543210" /><p className="text-xs text-muted-foreground">Use E.164 format.</p></div><div className="flex items-end rounded-lg bg-muted/30 p-3 text-xs text-muted-foreground">The test template and language are managed in the secure provider credentials section above.</div></div><div className="flex flex-col gap-3 rounded-lg border border-dashed p-4 text-sm sm:flex-row sm:items-center sm:justify-between"><div><p className="font-medium">Send WhatsApp test</p><p className="mt-1 text-muted-foreground">The configured test template must already be approved in Meta and available to the configured phone number.</p>{whatsappTest.status !== "idle" && <p className={`mt-2 text-xs ${whatsappTest.status === "success" ? "text-emerald-700" : whatsappTest.status === "error" ? "text-destructive" : "text-muted-foreground"}`}>{whatsappTest.message}</p>}</div><Button variant="outline" onClick={() => void handleSendWhatsAppTest()} disabled={whatsappTest.status === "sending" || !settings.whatsapp_test_recipient || !credentialStatus.whatsapp.fields.WHATSAPP_TEST_TEMPLATE_NAME || !credentialStatus.whatsapp.configured} className="gap-2">{whatsappTest.status === "sending" ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}Send WhatsApp test</Button></div></CardContent>
          <CardFooter className="justify-between border-t bg-muted/30 px-6 py-4"><Link to="/admin/whatsapp" className="text-sm font-medium text-primary underline-offset-4 hover:underline">View WhatsApp usage and delivery history</Link><Button onClick={() => void handleSave()} disabled={saving} className="gap-2"><Save className="h-4 w-4" />{saving ? "Saving…" : "Save WhatsApp settings"}</Button></CardFooter>
        </Card>

        <Card>
          <CardHeader><div className="flex flex-wrap items-start justify-between gap-3"><div><CardTitle className="flex items-center gap-2"><Bot className="h-5 w-5" />Private AI diagnostics</CardTitle><CardDescription className="mt-1">Run a safe connectivity check or a small controlled load test against the configured Ollama server. No event or participant data is used.</CardDescription></div><Badge variant="outline">Admin only</Badge></div></CardHeader>
          <CardContent className="space-y-4"><div className="flex flex-wrap gap-2"><Button onClick={() => void handleTestAi()} disabled={testingAi} className="gap-2">{testingAi ? <><RefreshCw className="h-4 w-4 animate-spin" />Testing AI…</> : <><Bot className="h-4 w-4" />Test AI</>}</Button><Button variant="outline" onClick={() => void handleStartAiLoadTest()} disabled={startingLoadTest || ["queued", "running", "cooldown"].includes(aiLoadTest?.status ?? "idle")} className="gap-2">{startingLoadTest ? <><RefreshCw className="h-4 w-4 animate-spin" />Starting…</> : <><Bot className="h-4 w-4" />Load Test AI</>}</Button></div>{aiResult && <div className={`rounded-lg p-4 text-sm ${aiResult.success ? "bg-emerald-500/10 text-emerald-700" : "bg-destructive/10 text-destructive"}`}>{aiResult.success ? <><p className="font-semibold">AI connection successful · Model available: {aiResult.modelAvailable ? "Yes" : "No"}</p><p className="mt-2 whitespace-pre-wrap">{aiResult.response}</p><p className="mt-2 text-xs">Total response time: {aiResult.totalDuration?.toFixed(2)}s{aiResult.modelLoadDuration != null ? ` · Model load: ${aiResult.modelLoadDuration.toFixed(2)}s` : ""}</p></> : <><p className="font-semibold">AI connection failed</p><p className="mt-1">{aiResult.detail}</p></>}</div>}{aiLoadTest && aiLoadTest.status !== "idle" && <div className="space-y-3 rounded-lg border p-4 text-sm"><div className="flex flex-wrap items-center justify-between gap-2"><p className="font-semibold">Load test: {aiLoadTest.status} · Stage {aiLoadTest.stage}/{aiLoadTest.stageTotal}</p><span className="text-muted-foreground">{aiLoadTest.completed}/{aiLoadTest.total} requests · {aiLoadTest.successes} passed · {aiLoadTest.failures} failed</span></div>{aiLoadTest.error && <p className="text-destructive">{aiLoadTest.error}</p>}{aiLoadTest.stages && aiLoadTest.stages.length > 0 && <div className="overflow-x-auto"><table className="w-full min-w-[640px] text-left text-xs"><thead className="border-b text-muted-foreground"><tr><th className="py-2">Stage</th><th>Concurrency</th><th>Success / Fail</th><th>Avg</th><th>Max</th><th>P95</th><th>Tokens/s</th></tr></thead><tbody>{aiLoadTest.stages.map((stage) => <tr key={stage.stage} className="border-b last:border-0"><td className="py-2">{stage.stage}</td><td>{stage.concurrency}</td><td>{stage.successes} / {stage.failures}</td><td>{stage.average == null ? "—" : `${stage.average.toFixed(2)}s`}</td><td>{stage.maximum == null ? "—" : `${stage.maximum.toFixed(2)}s`}</td><td>{stage.p95 == null ? "—" : `${stage.p95.toFixed(2)}s`}</td><td>{stage.tokensPerSecond == null ? "—" : stage.tokensPerSecond.toFixed(1)}</td></tr>)}</tbody></table></div>}{aiLoadTest.status === "completed" && <p className="font-medium text-emerald-700">Estimated recommendation: maximum concurrency {aiLoadTest.recommendation}. This is a small measurement, not a capacity guarantee.</p>}</div>}</CardContent>
        </Card>
      </>}
    </div>
  </AdminDashboardLayout>;
};

export default AdminCommunication;
