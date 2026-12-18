import { useRef, useState, useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import * as XLSX from "xlsx";
import { Users, ShieldCheck, Send, Upload, Download, Linkedin, UploadCloud, Building2, Factory, UserRound, Globe2, MapPin, Sparkles, Coffee, RefreshCw, Clock, Mail } from "lucide-react";
import { motion, AnimatePresence } from "framer-motion";
import { PageHeader } from "@/layouts/PageHeader";
import { FormSection } from "@/components/smady/FormSection";
import { FieldInput } from "@/components/smady/FieldInput";
import { MultiSelectDropdown } from "@/components/smady/MultiSelectDropdown";
import { ButtonPrimary, ButtonOutline } from "@/components/smady/Button";
import { StatCard } from "@/components/smady/StatCard";
import { DataTable, type Column } from "@/components/smady/DataTable";
import { AvatarInitial } from "@/components/smady/AvatarStack";
import { StatusBadge } from "@/components/smady/Badge";
import { KebabMenu } from "@/components/smady/KebabMenu";
import { EmptyState } from "@/components/smady/EmptyState";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useAppData } from "@/context/AppDataContext";
import { toast } from "@/components/ui/sonner";
import { api } from "@/lib/api";
import type { Lead } from "@/types";
import { LeadDetailModal } from "@/components/smady/LeadDetailModal";
import { EditLeadModal } from "@/components/smady/EditLeadModal";
import { RunHistoryPicker } from "@/components/smady/RunHistoryPicker";
import { IcpPickerButton } from "@/components/smady/IcpPickerButton";
import { SendCampaignCard } from "@/components/smady/SendCampaignCard";
import { TARGET_INDUSTRIES, industriesForTargets, normalizeSavedIndustries, OTHER_INDUSTRY, restoreOtherSelection, resolveOtherSelection } from "@/lib/industryTaxonomy";
import { LEAD_COUNTRIES, LEAD_COUNTRY_SEARCH_ALIASES } from "@/lib/countries";

const roles = ["VP of Sales", "Head of Growth", "CRO", "Founder", "Director of Marketing"];
const cities = ["New York", "London", "Toronto", "Berlin", "Bengaluru"];
const companySizes = ["1-50", "50-200", "200-1000", "1000+"];
const PAGE_SIZE = 25;

const shimmerBar = "rounded-full bg-[linear-gradient(90deg,#FFE6D6_25%,#F9622C_50%,#FFE6D6_75%)] bg-[length:200%_100%] animate-shimmer";

export default function Leads() {
  const {
    leads,
    leadsTotal,
    leadsRunId,
    leadsVerifiedCount,
    leadsReadyCount,
    generatingLeads,
    leadsTimedOut,
    generateLeads,
    checkLeadsAgain,
    uploadLeads,
    updateLead,
    deleteLead,
    refreshLeads,
  } = useAppData();
  const [searchParams] = useSearchParams();
  const requestIdParam = searchParams.get("request_id");

  const formRef = useRef<HTMLDivElement>(null);
  const [selectedTargetIndustries, setSelectedTargetIndustries] = useState<string[]>([]);
  const [selectedSubIndustries, setSelectedSubIndustries] = useState<string[]>([]);
  const [customTargetIndustry, setCustomTargetIndustry] = useState("");
  const [customSubIndustry, setCustomSubIndustry] = useState("");
  const availableSubIndustries = industriesForTargets(selectedTargetIndustries);
  const [selectedRoles, setSelectedRoles] = useState<string[]>([]);
  const [leadSource, setLeadSource] = useState<"" | "linkedin" | "google_maps">("");
  const [selectedCountries, setSelectedCountries] = useState<string[]>([]);
  const [selectedCities, setSelectedCities] = useState<string[]>([]);
  const [companySize, setCompanySize] = useState(companySizes[1]);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadRows, setUploadRows] = useState<Record<string, unknown>[]>([]);
  const [uploadFileName, setUploadFileName] = useState("");
  const [uploading, setUploading] = useState(false);
  const uploadInputRef = useRef<HTMLInputElement>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [campaignOpen, setCampaignOpen] = useState(false);
  const [runInfo, setRunInfo] = useState<{ status: string; run_id: string; created_at: string } | null>(null);
  const [viewLead, setViewLead] = useState<Lead | null>(null);
  const [editLead, setEditLead] = useState<Lead | null>(null);
  const [page, setPage] = useState(1);
  const [showExecutionPicker, setShowExecutionPicker] = useState(() => !leadsRunId && !requestIdParam);

  // Restore the selected execution when returning from another page. The provider
  // keeps the selected run id, but the page-local view mode is recreated on mount.
  useEffect(() => {
    if (requestIdParam || !leadsRunId) return;
    setShowExecutionPicker(false);
    refreshLeads(leadsRunId, 0, PAGE_SIZE).catch(() => {});
  }, [requestIdParam, leadsRunId, refreshLeads]);

  // Reset to page 1 whenever the displayed run changes (new generate, or a different run picked)
  useEffect(() => {
    setPage(1);
  }, [leadsRunId]);

  const goToPage = (p: number) => {
    setPage(p);
    refreshLeads(leadsRunId || undefined, (p - 1) * PAGE_SIZE, PAGE_SIZE);
  };

  const handleUploadFile = async (file?: File) => {
    if (!file) return;
    if (!/\.(csv|xlsx|xls)$/i.test(file.name)) {
      toast.error("Choose a CSV or Excel file (.csv, .xlsx, .xls)");
      return;
    }
    try {
      const bytes = await file.arrayBuffer();
      const workbook = XLSX.read(bytes, { type: "array", cellDates: false });
      const firstSheet = workbook.Sheets[workbook.SheetNames[0]];
      if (!firstSheet) throw new Error("The selected file has no worksheet");
      const rows = XLSX.utils.sheet_to_json<Record<string, unknown>>(firstSheet, { defval: "", raw: false });
      if (!rows.length) throw new Error("The selected file has no lead rows");
      if (rows.length > 500) throw new Error("Upload up to 500 leads at a time");

      const normalizedRows = rows.map((row) => {
        const values = new Map(Object.entries(row).map(([key, value]) => [key.trim().toLowerCase().replace(/[^a-z0-9]/g, ""), value]));
        const pick = (...keys: string[]) => keys.map((key) => values.get(key)).find((value) => value !== undefined && String(value).trim() !== "") ?? "";
        const first = String(pick("firstname", "givenname")).trim();
        const last = String(pick("lastname", "surname", "familyname")).trim();
        const legacyIndustry = String(pick("industry", "sector")).trim();
        const mappedIndustry = normalizeSavedIndustries({ industry: legacyIndustry ? [legacyIndustry] : [] });
        return {
          name: pick("name", "fullname", "leadname", "contactname") || [first, last].filter(Boolean).join(" "),
          title: pick("title", "jobtitle", "position", "designation", "role"),
          company: pick("company", "companyname", "organization", "organizationname", "account"),
          domain: pick("domain", "website", "companydomain", "companywebsite"),
          email: pick("email", "emailaddress", "workemail"),
          phone: pick("phone", "phonenumber", "telephone", "mobile"),
          linkedin: pick("linkedin", "linkedinurl", "linkedinprofile"),
          industry: legacyIndustry,
          targetIndustry: pick("targetindustry", "targetindustrycategory") || mappedIndustry.targetIndustries[0] || "",
          subIndustry: pick("subindustry", "industry", "sector") || mappedIndustry.subIndustries[0] || "",
          location: pick("location", "city", "address"),
          country: pick("country", "countryname"),
          status: pick("status", "qualificationstatus") || "New",
        };
      }).filter((row) => Object.values(row).some((value) => String(value).trim()));
      if (!normalizedRows.length) throw new Error("No usable lead rows were found in this file");
      setUploadRows(normalizedRows);
      setUploadFileName(file.name);
    } catch (error) {
      setUploadRows([]);
      setUploadFileName("");
      toast.error(error instanceof Error ? error.message : "Could not read this file");
    }
  };

  const submitLeadUpload = async () => {
    if (!uploadRows.length || uploading) return;
    setUploading(true);
    try {
      const success = await uploadLeads(uploadRows);
      if (success) {
        setUploadOpen(false);
        setUploadRows([]);
        setUploadFileName("");
      }
    } finally {
      setUploading(false);
    }
  };

  const onSelectRun = (runId: string) => {
    setShowExecutionPicker(false);
    setPage(1);
    setRunInfo(null);
    refreshLeads(runId, 0, PAGE_SIZE);
  };

  // Reset to execution history view (back button)
  const onBackToExecutions = () => {
    setShowExecutionPicker(true);
    setRunInfo(null);
    setPage(1);
    setSelected([]);
  };

  // When navigating here with ?request_id, verify ownership and filter leads
  useEffect(() => {
    if (!requestIdParam) return;
    api.get(`/leads/status/${requestIdParam}`)
      .then(({ data }) => {
        setRunInfo(data);
        // Load leads filtered to this specific run
        if (data.run_id) refreshLeads(data.run_id, 0, PAGE_SIZE);
      })
      .catch(() => {
        // 404 = no access or not found, just ignore
      });
  }, [requestIdParam, refreshLeads]);

  // Reuse a saved ICP's industry segments, Roles, and Countries as lead filters —
  // done explicitly via the "Apply Saved ICP" picker now, not silently forced on every load.
  const applyIcp = (result: {
    targetIndustries?: string[];
    subIndustries?: string[];
    targetIndustry?: string[];
    subIndustry?: string[];
    industry?: string[];
    targetRoles?: string[];
    geography?: string[];
  }) => {
    const normalized = normalizeSavedIndustries(result);
    const targets = restoreOtherSelection(normalized.targetIndustries, TARGET_INDUSTRIES);
    const subIndustries = restoreOtherSelection(normalized.subIndustries, industriesForTargets(targets.selected));
    setSelectedTargetIndustries(targets.selected);
    setSelectedSubIndustries(subIndustries.selected);
    setCustomTargetIndustry(targets.customValue);
    setCustomSubIndustry(subIndustries.customValue);
    setSelectedRoles(result.targetRoles || []);
    setSelectedCountries(result.geography || []);
    toast.success("ICP filters applied");
  };


  const toggleSelect = (id: string) => setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));

  const toggleSelectAll = () => {
    if (selected.length === leads.length && leads.length > 0) {
      setSelected([]);
    } else {
      setSelected(leads.map((l) => l.id));
    }
  };

  const allSelectedFilters = [...selectedTargetIndustries, ...selectedSubIndustries, ...selectedRoles, ...selectedCountries, ...selectedCities];
  const estimatedMatches = allSelectedFilters.length === 0 ? 0 : Math.min(500, allSelectedFilters.length * 35 + 40);

  const onGenerate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!leadSource) {
      toast.error("Please select a lead source");
      return;
    }
    if (selectedTargetIndustries.includes(OTHER_INDUSTRY) && !customTargetIndustry.trim()) {
      toast.error("Please specify the other industry");
      return;
    }
    if (selectedSubIndustries.includes(OTHER_INDUSTRY) && !customSubIndustry.trim()) {
      toast.error("Please specify the other sub-industry");
      return;
    }
    const targetIndustries = resolveOtherSelection(selectedTargetIndustries, customTargetIndustry);
    const subIndustries = resolveOtherSelection(selectedSubIndustries, customSubIndustry);
    await generateLeads({
      leadSource,
      targetIndustries,
      subIndustries,
      // Keep sending the legacy field for existing webhook consumers.
      industries: subIndustries.length ? subIndustries : targetIndustries,
      roles: selectedRoles,
      countries: selectedCountries,
      cities: selectedCities,
      companySize,
    });
  };

  const columns: Column<Lead>[] = [
    {
      key: "checkbox",
      label: (
        <input
          type="checkbox"
          checked={selected.length > 0 && selected.length === leads.length && leads.length > 0}
          indeterminate={selected.length > 0 && selected.length < leads.length}
          onChange={toggleSelectAll}
          data-testid="lead-checkbox-select-all"
          className="h-4 w-4 rounded border-border text-primary-500 cursor-pointer"
          title={selected.length === leads.length && leads.length > 0 ? "Deselect all" : "Select all"}
        />
      ),
      render: (l) => (
        <input
          type="checkbox"
          checked={selected.includes(l.id)}
          onChange={() => toggleSelect(l.id)}
          data-testid={`lead-checkbox-${l.id}`}
          className="h-4 w-4 rounded border-border text-primary-500 cursor-pointer"
        />
      ),
    },
    {
      key: "lead",
      label: "Lead",
      sortable: true,
      render: (l) => (
        <button
          type="button"
          onClick={() => setViewLead(l)}
          data-testid={`lead-name-${l.id}`}
          className="flex items-center gap-3 text-left"
        >
          <AvatarInitial name={l.name} />
          <div>
            <p className="text-sm font-semibold text-ink hover:text-primary-600">{l.name}</p>
            <p className="text-xs text-muted">{l.title}</p>
          </div>
        </button>
      ),
    },
    { key: "company", label: "Company", render: (l) => <span className="text-sm text-body">{l.company}</span> },
    { key: "email", label: "Email", render: (l) => <span className="text-sm text-body">{String(l.email ?? "").trim() || "—"}</span> },
    { key: "phone", label: "Phone Number", render: (l) => <span className="text-sm text-body">{String(l.phone ?? "").trim() || "—"}</span> },
    {
      key: "linkedin",
      label: "LinkedIn",
      render: (l) =>
        l.linkedin ? (
          <a
            href={l.linkedin.startsWith("http") ? l.linkedin : `https://${l.linkedin}`}
            target="_blank"
            rel="noreferrer"
            className="max-w-[180px] truncate text-sm text-primary-600 hover:underline"
            data-testid={`lead-linkedin-${l.id}`}
          >
            {l.linkedin.replace(/^https?:\/\//, "")}
          </a>
        ) : (
          <span className="text-sm text-muted">—</span>
        ),
    },
    {
      key: "industry",
      label: "Industry",
      render: (l) => (
        <span className="text-sm text-body">
          {String(l.subIndustry || l.industry || l.targetIndustry || "").trim() || "—"}
        </span>
      ),
    },
    { key: "location", label: "Location", render: (l) => <span className="text-sm text-body">{String(l.location ?? "").trim() || "—"}</span> },
    {
      key: "kebab",
      label: "",
      render: (l) => (
        <KebabMenu
          testId={`lead-kebab-${l.id}`}
          items={[
            { label: "View lead", onClick: () => setViewLead(l) },
            { label: "Edit", onClick: () => setEditLead(l) },
            {
              label: "Remove",
              danger: true,
              onClick: () => {
                if (window.confirm(`Remove ${l.name || "this lead"}? This cannot be undone.`)) deleteLead(l.id);
              },
            },
          ]}
        />
      ),
    },
  ];

  const totalFound = leadsTotal;
  const verified = leadsVerifiedCount;
  const readyForOutreach = leadsReadyCount;

  const onDownload = async () => {
    if (leadsTotal === 0) return;
    const { data } = await api.get(`/leads?run_id=${leadsRunId}&limit=${leadsTotal}&offset=0`);
    const rows = data.leads.map((l: Lead) => ({
      Name: l.name,
      Title: l.title,
      Company: l.company,
      Domain: l.domain,
      Email: l.email,
      Phone: l.phone || "",
      LinkedIn: l.linkedin,
      Status: l.status,
      Source: l.source,
      "Lead Score": l.leadScore ?? "",
      Priority: l.priority || "",
      "ICP Match": l.icpMatch || "",
      Seniority: l.seniority || "",
      "Target Industry": l.targetIndustry || "",
      "Sub-Industry": l.subIndustry || l.industry || "",
      // Retain the old export column for spreadsheet workflows that still read it.
      Industry: l.industry || l.subIndustry || "",
      Employees: l.employees || "",
      Location: l.location || "",
      "Funding Stage": l.fundingStage || "",
      "Pain Points Matched": l.painPointsMatched || "",
      "Personalization Hook": l.personalizationHook || "",
      "Recommended Action": l.recommendedAction || "",
      "Sequence Progress": l.sequenceProgress,
      About: l.companyDescription || l.about,
    }));
    const sheet = XLSX.utils.json_to_sheet(rows);
    sheet["!cols"] = Object.keys(rows[0]).map(() => ({ wch: 22 }));
    const workbook = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(workbook, sheet, "Leads");
    XLSX.writeFile(workbook, `smady-leads-${new Date().toISOString().slice(0, 10)}.xlsx`);
    toast.success(`Exported ${rows.length} leads to Excel`);
  };

  return (
    <div data-testid="leads-page">
      <PageHeader
        actions={
          <>
            <IcpPickerButton onApply={applyIcp} />
          </>
        }
      />

      {/* Run context banner - only show when viewing a specific run, not picker */}
      {!showExecutionPicker && (leadsRunId || runInfo) && (
        <div className="mb-5 flex items-center gap-3 rounded-xl border border-primary-200/70 bg-primary-50/50 px-4 py-3">
          <Clock className="h-4 w-4 text-primary-600" strokeWidth={1.5} />
          <span className="text-sm text-primary-700">
            Showing leads from run ·{" "}
            <strong>{runInfo ? new Date(runInfo.created_at).toLocaleDateString(undefined, { dateStyle: "medium" }) : "selected run"}</strong>
            {runInfo && <>{" "}· Status: <StatusBadge status={runInfo.status} /></>}
          </span>
          <button
            className="ml-auto text-xs text-primary-600 underline underline-offset-2"
            onClick={onBackToExecutions}
          >
            Back to executions
          </button>
        </div>
      )}

      <div ref={formRef} className="relative rounded-2xl border border-primary-100/70 bg-surface p-6 shadow-card lg:p-8" data-testid="leads-filter-form-card">
        <div className="pointer-events-none absolute -right-16 -top-16 h-52 w-52 overflow-hidden rounded-full bg-gradient-to-br from-primary-200/40 to-accent/10 blur-3xl" aria-hidden />
        <div className="relative">
          <span className="inline-flex items-center gap-2 rounded-full border border-primary-200/60 bg-primary-50 px-3 py-1 text-xs font-bold text-primary-600 shadow-sm">
            <Sparkles className="h-3 w-3" strokeWidth={2} />
            Lead Sourcing Agent
          </span>
          <h2 className="mt-3 font-display text-xl font-extrabold text-ink">Find Leads Matching Your ICP</h2>
          <p className="mt-1 text-sm text-body">Filter by audience and location to source your next batch of leads.</p>
        </div>
        <form onSubmit={onGenerate} className="relative mt-6 space-y-5" data-testid="leads-filter-form">
          <FormSection label="Lead Source" step="00" icon={Globe2} tint>
            <div className="group relative sm:col-span-2">
              <label htmlFor="leads-source-select" className="mb-1.5 block text-xs font-semibold text-body">
                Lead Source <span className="text-primary-600" aria-hidden="true">*</span>
              </label>
              <Select
                value={leadSource}
                onValueChange={(value) => {
                  if (value === "linkedin" || value === "google_maps") setLeadSource(value);
                }}
              >
                <SelectTrigger
                  id="leads-source-select"
                  aria-required="true"
                  data-testid="leads-source-select"
                  className="h-11 w-full rounded-xl border border-border bg-white px-4 text-sm text-ink shadow-[inset_0_1px_2px_rgba(23,20,18,0.04)] transition-all duration-200 focus:border-primary-500 focus:outline-none focus:ring-4 focus:ring-primary-500/10"
                >
                  <SelectValue placeholder="Choose LinkedIn or Google Maps" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="linkedin">LinkedIn</SelectItem>
                  <SelectItem value="google_maps">Google Maps</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </FormSection>
          <FormSection label="Industry & Roles" step="01" icon={Factory} tint>
            <MultiSelectDropdown
              icon={Factory}
              label="Target Industry"
              placeholder="Select broad industries..."
              options={TARGET_INDUSTRIES}
              value={selectedTargetIndustries}
              onChange={(values) => {
                setSelectedTargetIndustries(values);
                if (!values.includes(OTHER_INDUSTRY)) setCustomTargetIndustry("");
                const allowed = industriesForTargets(values);
                setSelectedSubIndustries((current) => current.filter((industry) => allowed.includes(industry)));
                if (!allowed.includes(OTHER_INDUSTRY)) setCustomSubIndustry("");
              }}
              testId="leads-target-industry-select"
            />
            {selectedTargetIndustries.includes(OTHER_INDUSTRY) && (
              <FieldInput
                aria-label="Please specify your industry"
                placeholder="Please specify your industry"
                value={customTargetIndustry}
                onChange={(e) => setCustomTargetIndustry(e.target.value)}
                required
                data-testid="leads-custom-industry-input"
              />
            )}
            <MultiSelectDropdown
              icon={Factory}
              label="Sub-Industry"
              placeholder={selectedTargetIndustries.length ? "Select specific segments..." : "Select a target industry first..."}
              options={availableSubIndustries}
              value={selectedSubIndustries}
              onChange={(values) => {
                setSelectedSubIndustries(values);
                if (!values.includes(OTHER_INDUSTRY)) setCustomSubIndustry("");
              }}
              testId="leads-sub-industry-select"
            />
            {selectedSubIndustries.includes(OTHER_INDUSTRY) && (
              <FieldInput
                aria-label="Please specify your sub-industry"
                placeholder="Please specify your sub-industry"
                value={customSubIndustry}
                onChange={(e) => setCustomSubIndustry(e.target.value)}
                required
                data-testid="leads-custom-sub-industry-input"
              />
            )}
            <MultiSelectDropdown icon={UserRound} label="Target Roles" placeholder="Type or select a role..." options={roles} value={selectedRoles} onChange={setSelectedRoles} testId="leads-roles-select" />
          </FormSection>
          <FormSection label="Location" step="02" icon={Globe2}>
            <MultiSelectDropdown
              icon={Globe2}
              label="Countries"
              placeholder="Type or select a country..."
              options={LEAD_COUNTRIES}
              value={selectedCountries}
              searchAliases={LEAD_COUNTRY_SEARCH_ALIASES}
              onChange={setSelectedCountries}
              testId="leads-countries-select"
            />
            <MultiSelectDropdown icon={MapPin} label="Cities" placeholder="Type or select a city..." options={cities} value={selectedCities} onChange={setSelectedCities} testId="leads-cities-select" />
          </FormSection>
          <FormSection label="Company Size" step="03" icon={Building2} tint>
            <div className="group relative sm:col-span-2">
              <Building2 className="pointer-events-none absolute left-3.5 top-1/2 z-10 h-4 w-4 -translate-y-1/2 text-muted transition-colors duration-150 group-focus-within:text-primary-500" strokeWidth={1.5} />
              <Select value={companySize} onValueChange={setCompanySize}>
                <SelectTrigger
                  data-testid="leads-company-size-select"
                  className="h-11 w-full rounded-xl border border-border bg-white pl-10 pr-4 text-sm text-ink shadow-[inset_0_1px_2px_rgba(23,20,18,0.04)] transition-all duration-200 focus:border-primary-500 focus:outline-none focus:ring-4 focus:ring-primary-500/10"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {companySizes.map((s) => (
                    <SelectItem key={s} value={s}>
                      {s} employees
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </FormSection>

          <div
            className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-primary-200/70 bg-gradient-to-r from-primary-50/80 via-white to-orange-50/60 p-4 shadow-soft"
            data-testid="leads-search-summary"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[11px] font-extrabold uppercase tracking-wide text-primary-700">Search Summary:</span>
              {allSelectedFilters.length === 0 ? (
                <span className="text-sm text-muted">No filters selected yet</span>
              ) : (
                allSelectedFilters.map((c) => (
                  <span key={c} className="rounded-full bg-white px-3 py-1 text-xs font-semibold text-primary-600 shadow-soft">
                    {c}
                  </span>
                ))
              )}
            </div>
            <span
              className={`inline-flex items-center gap-2 rounded-full px-3.5 py-1.5 text-sm font-extrabold text-white shadow-md shadow-primary-500/20 ${
                allSelectedFilters.length > 0 ? "bg-primary-500 animate-pulse" : "bg-muted"
              }`}
              data-testid="leads-estimated-matches"
            >
              ~{estimatedMatches} leads match
            </span>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
            <div className="flex flex-wrap gap-3">
              <ButtonOutline type="button" icon={<Upload className="h-4 w-4" strokeWidth={1.5} />} onClick={() => setUploadOpen(true)} data-testid="leads-upload-button">
                Upload Leads
              </ButtonOutline>
              <ButtonOutline
                type="button"
                disabled={leads.length === 0}
                icon={<Download className="h-4 w-4" strokeWidth={1.5} />}
                onClick={onDownload}
                data-testid="leads-download-button"
              >
                Download Leads
              </ButtonOutline>
            </div>
            <ButtonPrimary
              type="submit"
              loading={generatingLeads}
              icon={<Users className="h-4 w-4" strokeWidth={1.5} />}
              className="shadow-[0_8px_24px_-4px_rgba(249,98,44,0.4)]"
              data-testid="leads-generate-button"
            >
              {generatingLeads ? "Sourcing leads…" : "Generate Leads"}
            </ButtonPrimary>
          </div>
        </form>
      </div>

      <div className="mt-6 grid grid-cols-1 gap-5 sm:grid-cols-3">
        <StatCard label="Total Leads Found" value={totalFound} icon={Users} />
        <StatCard label="Verified Emails" value={verified} icon={ShieldCheck} />
        <StatCard label="Ready for Outreach" value={readyForOutreach} icon={Send} />
      </div>

      {/* Recent Lead Generations - moved below stats */}
      {!requestIdParam && !generatingLeads && (showExecutionPicker || !!leadsRunId) && (
        <div className="mt-6" data-testid="leads-execution-history-card">
          <div className="rounded-2xl border border-primary-100/70 bg-surface p-6 shadow-card">
            <div className="flex items-center gap-3 mb-4">
              <Clock className="h-5 w-5 text-primary-600" strokeWidth={1.5} />
              <div>
                <h2 className="text-[15px] font-semibold text-ink">Recent Lead Generations</h2>
                <p className="text-xs text-muted mt-0.5">Select an execution to view its leads, or generate new ones below</p>
              </div>
            </div>
            <RunHistoryPicker selectedRunId={leadsRunId} onSelect={onSelectRun} />
          </div>
        </div>
      )}

      <div className="mt-6">
        {/* Only show generate form and leads if not in execution picker mode */}
        {!showExecutionPicker && (
          <>
            {/* Generating state — show coffee message + skeleton */}
            {generatingLeads && (
          <div className="space-y-4 rounded-2xl border border-primary-200/70 bg-surface p-6 shadow-card" data-testid="leads-loading-skeleton">
            <div className="flex items-center gap-3">
              <Coffee className="h-5 w-5 shrink-0 text-primary-500" strokeWidth={1.5} />
              <div>
                <p className="text-sm font-semibold text-ink">Request sent to the Agent</p>
                <p className="text-xs text-muted">We’re getting you the best leads — this usually takes 3–5 minutes. Perfect time for a coffee ☕</p>
              </div>
            </div>
            <div className="space-y-3 pt-2">
              <div className={`h-4 w-1/4 ${shimmerBar}`} />
              <div className="mt-4 space-y-3">
                <div className={`h-3 w-full ${shimmerBar}`} />
                <div className={`h-3 w-full ${shimmerBar}`} />
                <div className={`h-3 w-2/3 ${shimmerBar}`} />
              </div>
            </div>
          </div>
        )}

        {/* Timed-out state */}
        {leadsTimedOut && !generatingLeads && (
          <div className="rounded-2xl border border-amber-200 bg-amber-50/60 p-6 shadow-soft" data-testid="leads-timeout-card">
            <div className="flex items-start gap-4">
              <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-amber-100">
                <Clock className="h-5 w-5 text-amber-600" strokeWidth={1.5} />
              </div>
              <div className="flex-1">
                <p className="text-sm font-semibold text-ink">This is taking longer than expected</p>
                <p className="mt-1 text-sm text-muted">
                  The agent is still working on your request. n8n will call back as soon as it’s done.
                  You can check now or come back in a few minutes.
                </p>
                <div className="mt-4 flex gap-3">
                  <ButtonPrimary
                    onClick={checkLeadsAgain}
                    icon={<RefreshCw className="h-4 w-4" strokeWidth={1.5} />}
                    data-testid="leads-check-again-button"
                  >
                    Check Again
                  </ButtonPrimary>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* Empty state */}
        {!generatingLeads && !leadsTimedOut && leads.length === 0 && (
          <EmptyState
            icon={Users}
            title="No leads yet"
            subtitle="Fill in your ICP filters above and generate your first batch of leads."
            actionLabel="Go to Filters"
            onAction={() => formRef.current?.scrollIntoView({ behavior: "smooth" })}
          />
        )}

        {/* Leads table */}
        {!generatingLeads && leads.length > 0 && (
          <div className="rounded-2xl border border-primary-100/70 bg-surface p-6 shadow-card">
            <DataTable columns={columns} rows={leads} testId="leads-table" />
            {leadsTotal > PAGE_SIZE && (
              <div className="mt-5 flex items-center justify-between border-t border-border pt-4" data-testid="leads-pagination">
                <p className="text-xs text-muted">
                  Showing {(page - 1) * PAGE_SIZE + 1}–{Math.min(page * PAGE_SIZE, leadsTotal)} of {leadsTotal} leads
                </p>
                <div className="flex items-center gap-2">
                  <ButtonOutline data-testid="leads-prev-page-button" disabled={page === 1} onClick={() => goToPage(page - 1)}>
                    Previous
                  </ButtonOutline>
                  <ButtonOutline
                    data-testid="leads-next-page-button"
                    disabled={page * PAGE_SIZE >= leadsTotal}
                    onClick={() => goToPage(page + 1)}
                  >
                    Next
                  </ButtonOutline>
                </div>
              </div>
            )}
          </div>
        )}
          </>
        )}
      </div>

      <AnimatePresence>
        {selected.length > 0 && (
          <motion.div
            initial={{ opacity: 0, y: 40 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 40 }}
            className="fixed bottom-6 left-1/2 z-30 flex -translate-x-1/2 flex-wrap items-center justify-center gap-3 rounded-full border border-primary-500/40 bg-ink/95 px-6 py-3 shadow-[0_16px_40px_rgba(0,0,0,0.35)] backdrop-blur-md max-w-sm"
            data-testid="leads-bulk-action-bar"
          >
            <span className="text-sm text-white whitespace-nowrap">{selected.length} selected</span>
            <div className="flex flex-wrap items-center gap-2 justify-center">
              <ButtonPrimary
                onClick={() => setCampaignOpen(true)}
                className="h-8 text-xs px-3"
                icon={<Mail className="h-3 w-3" strokeWidth={2} />}
                data-testid="leads-send-campaign-button"
              >
                Send Campaign
              </ButtonPrimary>
              <button
                onClick={() => {
                  if (window.confirm(`Remove ${selected.length} lead(s)? This cannot be undone.`)) {
                    selected.forEach((id) => deleteLead(id));
                    setSelected([]);
                  }
                }}
                className="h-8 px-3 rounded-full text-xs font-semibold text-white/70 hover:text-white hover:bg-white/10 transition-colors"
                data-testid="leads-bulk-remove-button"
              >
                Remove
              </button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      <Dialog open={uploadOpen} onOpenChange={(open) => {
        if (!open && !uploading) {
          setUploadOpen(false);
          setUploadRows([]);
          setUploadFileName("");
        }
      }}>
        <DialogContent data-testid="leads-upload-modal">
          <DialogHeader>
            <DialogTitle>Upload Leads</DialogTitle>
          </DialogHeader>
          <input
            ref={uploadInputRef}
            type="file"
            accept=".csv,.xlsx,.xls,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/vnd.ms-excel"
            className="hidden"
            onChange={(event) => handleUploadFile(event.target.files?.[0])}
            data-testid="leads-upload-file-input"
          />
          <button
            type="button"
            onClick={() => uploadInputRef.current?.click()}
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => {
              event.preventDefault();
              handleUploadFile(event.dataTransfer.files?.[0]);
            }}
            className="group flex w-full flex-col items-center justify-center rounded-2xl border-2 border-dashed border-primary-300 bg-primary-50/30 py-10 text-center transition-colors hover:bg-primary-50/60"
          >
            <UploadCloud className="h-8 w-8 text-primary-500 transition-transform duration-200 group-hover:-translate-y-1" strokeWidth={1.5} />
            <p className="mt-3 text-sm text-body">{uploadFileName || "Drag & drop a CSV or Excel file, or click to browse"}</p>
            {uploadRows.length > 0 && <p className="mt-1 text-xs text-muted">{uploadRows.length} leads ready to import</p>}
            <p className="mt-2 text-xs text-muted">Up to 500 rows · CSV, XLSX, or XLS</p>
          </button>
          <ButtonPrimary
            fullWidth
            className="mt-2"
            loading={uploading}
            disabled={!uploadRows.length}
            onClick={submitLeadUpload}
            data-testid="leads-upload-confirm-button"
          >
            {uploading ? "Uploading…" : uploadRows.length ? `Upload ${uploadRows.length} leads` : "Select a file to upload"}
          </ButtonPrimary>
        </DialogContent>
      </Dialog>

      <LeadDetailModal lead={viewLead} open={!!viewLead} onOpenChange={(v) => !v && setViewLead(null)} />
      <EditLeadModal lead={editLead} open={!!editLead} onOpenChange={(v) => !v && setEditLead(null)} onSave={updateLead} />
      <SendCampaignCard
        open={campaignOpen}
        onOpenChange={setCampaignOpen}
        selectedLeadIds={selected}
        onSuccess={() => setSelected([])}
        title={selected.length === 1 ? "Send Campaign to Lead" : `Send Campaign to ${selected.length} Leads`}
        subtitle={selected.length === 1 ? "Create and send a campaign directly to this lead" : `Create a campaign for your selected leads`}
      />
    </div>
  );
}
