import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import {
  Users,
  Cpu,
  MessageSquare,
  Mic,
  ArrowRight,
  Building2,
  BookOpen,
  History,
  Check,
  Code2,
  Layers,
  Clock,
  ListChecks,
  FileText,
  Upload,
  Sparkles,
  GraduationCap,
  Loader2,
  Plus,
  X,
  AlertCircle,
  Briefcase,
  ChevronDown,
  ChevronUp,
} from 'lucide-react';
import { toast } from 'sonner';
import { authFetch, authFetchFormData, extractApiError } from '@/services/api';
import { AppShell } from '@/components/layout/AppShell';
import { PageHeader, StatusBadge } from '@/components/shared';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Slider } from '@/components/ui/slider';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { cn } from '@/lib/utils';

type ExperienceLevel = 'student_intern' | 'fresher' | 'mid' | 'senior';

interface ResumeOption {
  id: string;
  original_filename: string;
  version: number;
  has_analysis: boolean;
  overall_score?: number | null;
}

const EXPERIENCE_LEVELS: Array<{
  key: ExperienceLevel;
  label: string;
  hint: string;
}> = [
  { key: 'student_intern', label: 'Student / Intern', hint: 'Easy start · CS basics' },
  { key: 'fresher', label: 'Fresher / New Grad', hint: '0–1 yrs · Fundamentals' },
  { key: 'mid', label: 'Mid-Level (1–3 Yrs)', hint: 'APIs & trade-offs' },
  { key: 'senior', label: 'Senior', hint: 'Scale & architecture' },
];

const QUICK_SKILL_SUGGESTIONS = ['Python', 'Java', 'React', 'SQL', 'DSA', 'C++', 'TypeScript', 'Node.js'];

const ROUNDS = [
  {
    key: 'hr',
    icon: Users,
    title: 'HR Interview',
    desc: 'Communication clarity, career trajectory, role alignment, and cultural fit.',
    focus: 'Background & Motivation',
  },
  {
    key: 'technical',
    icon: Cpu,
    title: 'Technical Interview',
    desc: 'Core CS fundamentals, APIs, databases, debugging, and engineering trade-offs.',
    focus: 'Core Engineering',
  },
  {
    key: 'dsa',
    icon: Code2,
    title: 'DSA Round',
    desc: 'Algorithms, data structures, Big-O optimization, and edge-case walkthroughs.',
    focus: 'Algorithms & Complexity',
  },
  {
    key: 'system_design',
    icon: Layers,
    title: 'System Design',
    desc: 'Scalable architecture, sharding, caching, queues, and reliability trade-offs.',
    focus: 'Distributed Architecture',
  },
  {
    key: 'behavioral',
    icon: MessageSquare,
    title: 'Behavioral Interview',
    desc: 'Conflict resolution, ownership, and project delivery using the STAR method.',
    focus: 'Leadership & Execution',
  },
  {
    key: 'resume_grill',
    icon: FileText,
    title: 'Resume & Project Deep-Dive',
    desc: 'Deep questioning on your actual resume projects, architectural choices, bugs, and skills.',
    focus: 'Your Projects & Skills',
    requiresResume: true,
  },
];

const QUESTION_PRESETS = [
  { count: 3, label: '3Q Quick', sub: '~8m' },
  { count: 5, label: '5Q Standard', sub: '~15m' },
  { count: 10, label: '10Q Deep', sub: '~30m' },
  { count: 15, label: '15Q Full', sub: '~45m' },
];

const TIMED_PRESETS = [15, 30, 45];

const LOOP_PRESETS = [
  {
    key: 'swe',
    title: '3-Round SWE Loop',
    rounds: ['dsa', 'system_design', 'behavioral'],
    label: 'DSA → System Design → Behavioral',
  },
  {
    key: 'campus',
    title: 'Campus / Intern Loop',
    rounds: ['technical', 'behavioral', 'hr'],
    label: 'Technical → Behavioral → HR',
  },
] as const;

export default function InterviewLobby() {
  const [selected, setSelected] = useState<string>('technical');
  const [mode, setMode] = useState<'questions' | 'timed'>('questions');
  const [launchMode, setLaunchMode] = useState<'single' | 'loop'>('single');
  const [selectedLoopPreset, setSelectedLoopPreset] = useState<(typeof LOOP_PRESETS)[number]['key']>('swe');
  const [startingLoop, setStartingLoop] = useState(false);
  const [numQ, setNumQ] = useState<number[]>([5]);
  const [durationMins, setDurationMins] = useState<number>(30);

  const [experienceLevel, setExperienceLevel] = useState<ExperienceLevel>('fresher');
  const [resumes, setResumes] = useState<ResumeOption[]>([]);
  const [resumesLoading, setResumesLoading] = useState(true);
  const [selectedResumeVal, setSelectedResumeVal] = useState<string>('none');
  const [customSkills, setCustomSkills] = useState<string[]>([]);
  const [skillInput, setSkillInput] = useState('');
  const [showJd, setShowJd] = useState(false);
  const [jobDescription, setJobDescription] = useState('');
  const [quickUploading, setQuickUploading] = useState(false);
  const [analyzingId, setAnalyzingId] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const navigate = useNavigate();

  const fetchResumes = useCallback(async (preferId?: string) => {
    setResumesLoading(true);
    try {
      const res = await authFetch('/resume/list');
      if (!res.ok) return;
      const data = await res.json();
      const list: ResumeOption[] = Array.isArray(data) ? data : [];
      setResumes(list);
      if (preferId && list.some((r) => r.id === preferId)) {
        setSelectedResumeVal(preferId);
      } else if (list.length > 0) {
        const analyzed = list.find((r) => r.has_analysis) || list[0];
        setSelectedResumeVal((prev) => (prev !== 'none' && list.some((r) => r.id === prev) ? prev : analyzed.id));
      } else {
        setSelectedResumeVal('none');
      }
    } catch {
      // non-blocking; user can still start without resume
    } finally {
      setResumesLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchResumes();
  }, [fetchResumes]);

  const activeResume = resumes.find((r) => r.id === selectedResumeVal) || null;
  const useResume = selectedResumeVal !== 'none' && activeResume !== null;
  const hasReadyResume = useResume && Boolean(activeResume?.has_analysis);

  const handleQuickUpload = async (file?: File) => {
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (!lower.endsWith('.pdf') && !lower.endsWith('.docx')) {
      toast.error('Please upload a PDF or DOCX file.');
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      toast.error('File too large. Maximum size is 5 MB.');
      return;
    }
    setQuickUploading(true);
    try {
      const fd = new FormData();
      fd.append('file', file);
      const upRes = await authFetchFormData('/resume/upload', fd);
      const upData = await upRes.json().catch(() => null);
      if (!upRes.ok) {
        throw new Error(extractApiError(upData, 'Resume upload failed.'));
      }
      const newId = upData?.id;
      if (!newId) throw new Error('Upload succeeded but resume ID was missing.');

      const anRes = await authFetch(`/resume/${newId}/analyze`, {
        method: 'POST',
        body: JSON.stringify({}),
      });
      const anData = await anRes.json().catch(() => null);
      if (!anRes.ok) {
        await fetchResumes(newId);
        throw new Error(extractApiError(anData, 'Uploaded, but automatic analysis failed.'));
      }

      await fetchResumes(newId);
      toast.success(`"${file.name}" uploaded and analyzed for your interview.`);
    } catch (err: any) {
      toast.error(err?.message || 'Quick upload failed.');
    } finally {
      setQuickUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  const handleAnalyzeSelected = async (resumeId: string) => {
    setAnalyzingId(resumeId);
    try {
      const res = await authFetch(`/resume/${resumeId}/analyze`, {
        method: 'POST',
        body: JSON.stringify({}),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok) {
        throw new Error(extractApiError(data, 'Resume analysis failed.'));
      }
      await fetchResumes(resumeId);
      toast.success('Resume analyzed and ready.');
    } catch (err: any) {
      toast.error(err?.message || 'Could not analyze resume.');
    } finally {
      setAnalyzingId(null);
    }
  };

  const toggleSkill = (skill: string) => {
    const trimmed = skill.trim();
    if (!trimmed) return;
    setCustomSkills((prev) =>
      prev.some((s) => s.toLowerCase() === trimmed.toLowerCase())
        ? prev.filter((s) => s.toLowerCase() !== trimmed.toLowerCase())
        : prev.length < 12
          ? [...prev, trimmed]
          : prev,
    );
  };

  const addSkillFromInput = () => {
    const parts = skillInput
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    if (parts.length === 0) return;
    setCustomSkills((prev) => {
      const next = [...prev];
      for (const p of parts) {
        if (next.length < 12 && !next.some((s) => s.toLowerCase() === p.toLowerCase())) {
          next.push(p);
        }
      }
      return next;
    });
    setSkillInput('');
  };

  const isLoopMode = launchMode === 'loop';
  const selectedRound = ROUNDS.find((r) => r.key === selected);
  const blockedForResumeGrill = !isLoopMode && selected === 'resume_grill' && !hasReadyResume;

  const handleStart = () => {
    if (!selected || blockedForResumeGrill) return;
    const params = new URLSearchParams({
      mode,
      experience_level: experienceLevel,
      use_resume: String(useResume),
    });
    if (mode === 'timed') {
      params.set('duration', String(durationMins));
    } else {
      params.set('questions', String(numQ[0]));
    }
    if (useResume && activeResume) {
      params.set('resume_id', activeResume.id);
    } else if (customSkills.length > 0) {
      params.set('custom_skills', customSkills.join(','));
    }
    const cleanJd = jobDescription.trim();
    navigate(`/ai-interview/${selected}?${params.toString()}`, {
      state: cleanJd ? { jobDescription: cleanJd } : undefined,
    });
  };

  const handleStartLoop = async () => {
    const preset = LOOP_PRESETS.find((item) => item.key === selectedLoopPreset);
    if (!preset || startingLoop) return;
    setStartingLoop(true);
    try {
      const data: any = await (async () => {
        const res = await authFetch('/ai-interview/loops/start', {
          method: 'POST',
          body: JSON.stringify({
            rounds: [...preset.rounds],
            target_company: null,
            target_role: null,
            experience_level: experienceLevel,
            ...(useResume && activeResume ? { resume_id: activeResume.id, use_resume: true } : { use_resume: false }),
            ...(jobDescription.trim() ? { job_description: jobDescription.trim() } : {}),
            max_questions: numQ[0],
          }),
        });
        const body = await res.json().catch(() => null);
        if (!res.ok) throw new Error(extractApiError(body, `Failed to start onsite loop (${res.status})`));
        return body;
      })();

      const first = data.loop.rounds[0];
      const params = new URLSearchParams({
        loopId: data.loop_id,
        sessionId: first.session_id,
        mode: 'questions',
        questions: String(first.max_questions || numQ[0]),
        experience_level: experienceLevel,
        use_resume: String(useResume),
      });
      if (useResume && activeResume) params.set('resume_id', activeResume.id);

      const cleanJd = jobDescription.trim();
      navigate(`/ai-interview/${first.round_type}?${params.toString()}`, {
        state: {
          ...(cleanJd ? { jobDescription: cleanJd } : {}),
          ...(data.current_session ? { initialSession: data.current_session } : {}),
        },
      });
    } catch (err: any) {
      toast.error(err?.message || 'Could not start onsite loop.');
    } finally {
      setStartingLoop(false);
    }
  };

  return (
    <AppShell pageTitle="AI Interview">
      <div className="space-y-6">
        <PageHeader
          breadcrumbs={[{ label: 'Workspace', to: '/dashboard' }, { label: 'AI Interview' }]}
          title="Adaptive AI Interview"
          description={
            isLoopMode
              ? 'Choose a multi-round onsite preset and questions per round. The LangGraph interviewer adapts difficulty and follow-ups across every round.'
              : 'Select an interview round and question count. The LangGraph interviewer adapts difficulty and follow-ups based on your answers and uploaded resume.'
          }
          actions={
            <div className="flex items-center gap-2">
              <Button asChild variant="outline" size="sm">
                <Link to="/interview-history">
                  <History className="size-3.5" />
                  History
                </Link>
              </Button>
              <Button asChild variant="outline" size="sm">
                <Link to="/company-prep">
                  <Building2 className="size-3.5" />
                  Company Prep
                </Link>
              </Button>
            </div>
          }
        />

        <section className="rounded-xl border border-border bg-card p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <Label className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
                Interview Mode
              </Label>
              <p className="text-xs text-muted-foreground mt-1">
                Practice one round or complete a multi-round onsite loop.
              </p>
            </div>
            <div className="inline-flex rounded-lg border border-border bg-muted/40 p-0.5">
              <button
                type="button"
                onClick={() => setLaunchMode('single')}
                className={cn(
                  'rounded-md px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer',
                  launchMode === 'single'
                    ? 'bg-background text-foreground shadow-xs'
                    : 'text-muted-foreground hover:text-foreground',
                )}
              >
                Single Round
              </button>
              <button
                type="button"
                onClick={() => setLaunchMode('loop')}
                className={cn(
                  'rounded-md px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer',
                  launchMode === 'loop'
                    ? 'bg-background text-foreground shadow-xs'
                    : 'text-muted-foreground hover:text-foreground',
                )}
              >
                Full Onsite Loop
              </button>
            </div>
          </div>

          {launchMode === 'loop' && (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              {LOOP_PRESETS.map((preset) => {
                const active = selectedLoopPreset === preset.key;
                return (
                  <button
                    key={preset.key}
                    type="button"
                    onClick={() => setSelectedLoopPreset(preset.key)}
                    className={cn(
                      'text-left rounded-lg border p-3 transition-colors cursor-pointer',
                      active
                        ? 'border-primary bg-primary/10 ring-1 ring-primary/25'
                        : 'border-border bg-background hover:bg-accent/40',
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm font-semibold text-foreground">{preset.title}</span>
                      {active && <StatusBadge tone="accent"><Check className="size-3" />Selected</StatusBadge>}
                    </div>
                    <p className="text-xs text-muted-foreground mt-1">{preset.label}</p>
                  </button>
                );
              })}
            </div>
          )}
        </section>

        {/* Round Cards (Single Round mode only) */}
        {!isLoopMode && (
          <section className="space-y-2.5">
            <Label className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
              1. Choose Round Type
            </Label>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
              {ROUNDS.map((round) => {
                const Icon = round.icon;
                const isSelected = selected === round.key;
                return (
                  <button
                    key={round.key}
                    type="button"
                    onClick={() => setSelected(round.key)}
                    className={cn(
                      'text-left rounded-xl border p-5 transition-colors flex flex-col justify-between gap-4 cursor-pointer',
                      isSelected
                        ? 'border-primary bg-primary/5 ring-1 ring-primary/30'
                        : 'border-border bg-card hover:bg-accent/40',
                    )}
                  >
                    <div className="space-y-3">
                      <div className="flex items-center justify-between gap-2">
                        <span
                          className={cn(
                            'size-9 rounded-lg border flex items-center justify-center',
                            isSelected
                              ? 'border-primary/30 bg-primary/10 text-primary'
                              : 'border-border bg-muted text-muted-foreground',
                          )}
                        >
                          <Icon className="size-4" />
                        </span>
                        <div className="flex items-center gap-1.5">
                          {round.requiresResume && (
                            <StatusBadge tone={hasReadyResume ? 'success' : 'warning'}>
                              {hasReadyResume ? 'Resume Ready' : 'Requires Resume'}
                            </StatusBadge>
                          )}
                          {isSelected && (
                            <StatusBadge tone="accent">
                              <Check className="size-3" />
                              Selected
                            </StatusBadge>
                          )}
                        </div>
                      </div>
                      <div>
                        <h3 className="text-sm font-semibold text-foreground">{round.title}</h3>
                        <p className="text-xs text-muted-foreground mt-1 leading-relaxed">
                          {round.desc}
                        </p>
                      </div>
                    </div>
                    <span className="text-[11px] font-mono text-muted-foreground">
                      Focus: {round.focus}
                    </span>
                  </button>
                );
              })}
            </div>
          </section>
        )}

        {/* Candidate Profile & Resume */}
        <section className="space-y-2.5">
          <Label className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
            {isLoopMode
              ? '1. Candidate Profile & Resume (Optional)'
              : '2. Candidate Profile & Resume (Optional except Deep-Dive)'}
          </Label>
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
            {/* Experience Level */}
            <Card className="lg:col-span-5 shadow-none">
              <CardHeader className="pb-3">
                <CardTitle className="text-sm font-medium flex items-center gap-2">
                  <GraduationCap className="size-4 text-primary" />
                  Experience Level
                </CardTitle>
                <CardDescription className="text-xs">
                  Calibrates starting difficulty, question framing, and grading expectations.
                </CardDescription>
              </CardHeader>
              <CardContent className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                {EXPERIENCE_LEVELS.map((lvl) => {
                  const active = experienceLevel === lvl.key;
                  return (
                    <button
                      key={lvl.key}
                      type="button"
                      onClick={() => setExperienceLevel(lvl.key)}
                      className={cn(
                        'text-left rounded-lg border px-3 py-2.5 transition-colors cursor-pointer',
                        active
                          ? 'border-primary bg-primary/10 ring-1 ring-primary/25'
                          : 'border-border bg-background hover:bg-accent/40',
                      )}
                    >
                      <div className="text-xs font-semibold text-foreground">{lvl.label}</div>
                      <div className="text-[11px] text-muted-foreground mt-0.5">{lvl.hint}</div>
                    </button>
                  );
                })}
              </CardContent>
            </Card>

            {/* Resume Selection / Quick Upload / Optional Skills */}
            <Card className="lg:col-span-7 shadow-none">
              <CardHeader className="pb-3">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div>
                    <CardTitle className="text-sm font-medium flex items-center gap-2">
                      <FileText className="size-4 text-primary" />
                      Resume &amp; Skills Context
                    </CardTitle>
                    <CardDescription className="text-xs">
                      {isLoopMode
                        ? 'Attach a resume for project-tailored questions across your loop, or start with standard questions.'
                        : 'Attach a resume for project-tailored questions, add quick skills, or start with standard questions.'}
                    </CardDescription>
                  </div>
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    className="hidden"
                    onChange={(e) => handleQuickUpload(e.target.files?.[0])}
                  />
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={quickUploading}
                    onClick={() => fileInputRef.current?.click()}
                  >
                    {quickUploading ? (
                      <Loader2 className="size-3.5 animate-spin" />
                    ) : (
                      <Upload className="size-3.5" />
                    )}
                    {quickUploading ? 'Uploading & Analyzing…' : 'Quick Upload PDF / DOCX'}
                  </Button>
                </div>
              </CardHeader>
              <CardContent className="space-y-3">
                {resumesLoading ? (
                  <p className="text-xs text-muted-foreground">Checking your uploaded resumes…</p>
                ) : resumes.length > 0 ? (
                  <div className="space-y-2.5">
                    <div className="flex flex-col sm:flex-row gap-2 sm:items-center">
                      <Select value={selectedResumeVal} onValueChange={setSelectedResumeVal}>
                        <SelectTrigger className="flex-1 h-9 text-xs" aria-label="Select resume for interview">
                          <SelectValue placeholder="Choose a resume" />
                        </SelectTrigger>
                        <SelectContent>
                          {resumes.map((r) => (
                            <SelectItem key={r.id} value={r.id}>
                              {r.original_filename} (v{r.version})
                              {r.has_analysis
                                ? r.overall_score != null
                                  ? ` · Score ${Math.round(r.overall_score)}`
                                  : ' · Analyzed'
                                : ' · Needs analysis'}
                            </SelectItem>
                          ))}
                          <SelectItem value="none">None — Standard Questions Only</SelectItem>
                        </SelectContent>
                      </Select>

                      {useResume && activeResume && !activeResume.has_analysis && (
                        <Button
                          type="button"
                          size="sm"
                          variant="secondary"
                          disabled={analyzingId === activeResume.id}
                          onClick={() => handleAnalyzeSelected(activeResume.id)}
                        >
                          {analyzingId === activeResume.id ? (
                            <Loader2 className="size-3.5 animate-spin" />
                          ) : (
                            <Sparkles className="size-3.5" />
                          )}
                          Analyze Now
                        </Button>
                      )}
                    </div>

                    {useResume && activeResume && !activeResume.has_analysis && (
                      <p className="text-[11px] text-warning">
                        This resume has not been analyzed yet. Click &ldquo;Analyze Now&rdquo; so the interviewer can read your projects and skills.
                      </p>
                    )}
                  </div>
                ) : (
                  <div className="rounded-lg border border-dashed border-border bg-muted/25 px-3.5 py-3 text-xs text-muted-foreground flex items-start gap-2.5">
                    <Sparkles className="size-4 text-primary shrink-0 mt-0.5" />
                    <div>
                      <p className="font-medium text-foreground">
                        No resume uploaded yet — uploading a PDF or DOCX unlocks project &amp; skill-tailored questions.
                      </p>
                      <p className="mt-0.5">
                        Use <strong>Quick Upload PDF / DOCX</strong> above
                        {isLoopMode ? '' : ', add quick skills below,'} or start right away with standard round questions.
                      </p>
                    </div>
                  </div>
                )}

                {/* Optional Quick Skills fallback when no resume is attached (Single Round mode) */}
                {!isLoopMode && !useResume && (
                  <div className="space-y-2 pt-1 border-t border-border/60">
                    <div className="flex items-center justify-between gap-2">
                      <Label htmlFor="lobby-quick-skills" className="text-xs text-muted-foreground">
                        Optional Quick Skills (for tailored topics without a resume)
                      </Label>
                      {customSkills.length > 0 && (
                        <button
                          type="button"
                          onClick={() => setCustomSkills([])}
                          className="text-[11px] text-muted-foreground hover:text-foreground cursor-pointer"
                        >
                          Clear
                        </button>
                      )}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {QUICK_SKILL_SUGGESTIONS.map((sk) => {
                        const active = customSkills.some((s) => s.toLowerCase() === sk.toLowerCase());
                        return (
                          <button
                            key={sk}
                            type="button"
                            onClick={() => toggleSkill(sk)}
                            className={cn(
                              'px-2 py-1 rounded border text-[11px] font-medium transition-colors cursor-pointer',
                              active
                                ? 'border-primary bg-primary/10 text-primary'
                                : 'border-border bg-background text-muted-foreground hover:text-foreground',
                            )}
                          >
                            {sk}
                          </button>
                        );
                      })}
                      {customSkills
                        .filter(
                          (sk) => !QUICK_SKILL_SUGGESTIONS.some((s) => s.toLowerCase() === sk.toLowerCase()),
                        )
                        .map((sk) => (
                          <span
                            key={sk}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded border border-primary bg-primary/10 text-primary text-[11px] font-medium"
                          >
                            {sk}
                            <button
                              type="button"
                              aria-label={`Remove ${sk}`}
                              onClick={() => toggleSkill(sk)}
                              className="cursor-pointer"
                            >
                              <X className="size-3" />
                            </button>
                          </span>
                        ))}
                    </div>
                    <div className="flex gap-2">
                      <Input
                        id="lobby-quick-skills"
                        value={skillInput}
                        onChange={(e) => setSkillInput(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') {
                            e.preventDefault();
                            addSkillFromInput();
                          }
                        }}
                        placeholder="Add custom skill (e.g., FastAPI, MongoDB) and press Enter…"
                        className="h-8 text-xs"
                      />
                      <Button type="button" variant="outline" size="sm" className="h-8" onClick={addSkillFromInput}>
                        <Plus className="size-3.5" />
                        Add
                      </Button>
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>
          </div>

          {/* Collapsible Target Job Description */}
          <Card className="shadow-none">
            <CardHeader className="py-3">
              <div className="flex items-center justify-between gap-3">
                <button
                  type="button"
                  onClick={() => setShowJd((v) => !v)}
                  className="flex items-center gap-2 text-left cursor-pointer"
                >
                  <Briefcase className="size-4 text-primary shrink-0" />
                  <div>
                    <span className="text-sm font-medium text-foreground">
                      Paste Target Job Description (Optional)
                    </span>
                    <p className="text-xs text-muted-foreground">
                      Focuses questions on the overlap and gaps between your profile and the target role requirements.
                    </p>
                  </div>
                </button>
                <div className="flex items-center gap-2 shrink-0">
                  {jobDescription.trim() && (
                    <StatusBadge tone="accent">JD Attached</StatusBadge>
                  )}
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => setShowJd((v) => !v)}
                    aria-expanded={showJd}
                  >
                    {showJd ? <ChevronUp className="size-4" /> : <ChevronDown className="size-4" />}
                    {showJd ? 'Hide' : 'Add JD'}
                  </Button>
                </div>
              </div>
            </CardHeader>
            {showJd && (
              <CardContent className="pt-0 space-y-2">
                <Textarea
                  id="lobby-target-jd"
                  value={jobDescription}
                  onChange={(e) => setJobDescription(e.target.value.slice(0, 4000))}
                  rows={4}
                  maxLength={4000}
                  placeholder="Paste the job description or required skills (e.g., Python, FastAPI, Redis, distributed systems, REST APIs)…"
                />
                <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                  <span>{jobDescription.length}/4000 characters</span>
                  {jobDescription && (
                    <button
                      type="button"
                      onClick={() => setJobDescription('')}
                      className="hover:text-foreground cursor-pointer"
                    >
                      Clear JD
                    </button>
                  )}
                </div>
              </CardContent>
            )}
          </Card>
        </section>

        {/* Session Configuration */}
        <section className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <Card className="lg:col-span-7 shadow-none">
            <CardHeader className="pb-3">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <CardTitle className="text-sm font-medium">Session Length &amp; Mode</CardTitle>
                  <CardDescription className="text-xs">
                    {isLoopMode
                      ? 'Choose 1 to 20 adaptive questions per round in your onsite loop'
                      : mode === 'questions'
                        ? 'Choose a quick preset or set 1 to 20 adaptive questions'
                        : 'Time-boxed session — interviewer wraps up when the timer expires'}
                  </CardDescription>
                </div>
                {!isLoopMode && (
                  <div className="inline-flex rounded-lg border border-border bg-muted/40 p-0.5">
                    <button
                      type="button"
                      onClick={() => setMode('questions')}
                      className={cn(
                        'inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
                        mode === 'questions'
                          ? 'bg-background text-foreground shadow-xs'
                          : 'text-muted-foreground hover:text-foreground',
                      )}
                    >
                      <ListChecks className="size-3.5" />
                      Questions
                    </button>
                    <button
                      type="button"
                      onClick={() => setMode('timed')}
                      className={cn(
                        'inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer',
                        mode === 'timed'
                          ? 'bg-background text-foreground shadow-xs'
                          : 'text-muted-foreground hover:text-foreground',
                      )}
                    >
                      <Clock className="size-3.5" />
                      Timed
                    </button>
                  </div>
                )}
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              {isLoopMode || mode === 'questions' ? (
                <>
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <div className="flex flex-wrap gap-2">
                      {QUESTION_PRESETS.map((p) => (
                        <button
                          key={p.count}
                          type="button"
                          onClick={() => setNumQ([p.count])}
                          className={cn(
                            'px-2.5 py-1.5 rounded-md border text-xs font-medium transition-colors cursor-pointer',
                            numQ[0] === p.count
                              ? 'border-primary bg-primary/10 text-primary'
                              : 'border-border bg-background text-muted-foreground hover:text-foreground',
                          )}
                        >
                          {p.label}{' '}
                          <span className="text-[10px] opacity-75 font-mono">{p.sub}</span>
                        </button>
                      ))}
                    </div>
                    <span className="text-xl font-semibold font-mono tabular-nums text-foreground">
                      {numQ[0]}{' '}
                      <span className="text-xs font-normal text-muted-foreground">
                        {numQ[0] === 1 ? 'question' : 'questions'}
                        {isLoopMode ? ' / round' : ''}
                      </span>
                    </span>
                  </div>
                  <Slider
                    value={numQ}
                    onValueChange={setNumQ}
                    min={1}
                    max={20}
                    step={1}
                    aria-label="Number of questions"
                  />
                  <div className="flex justify-between text-[11px] font-mono text-muted-foreground">
                    <span>1 (Warm-up)</span>
                    <span>5 (Standard)</span>
                    <span>10 (Deep)</span>
                    <span>20 (Marathon)</span>
                  </div>
                </>
              ) : (
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <div className="flex flex-wrap gap-2">
                      {TIMED_PRESETS.map((mins) => (
                        <button
                          key={mins}
                          type="button"
                          onClick={() => setDurationMins(mins)}
                          className={cn(
                            'px-3 py-1.5 rounded-md border text-xs font-medium transition-colors cursor-pointer',
                            durationMins === mins
                              ? 'border-primary bg-primary/10 text-primary'
                              : 'border-border bg-background text-muted-foreground hover:text-foreground',
                          )}
                        >
                          {mins} min
                        </button>
                      ))}
                    </div>
                    <span className="text-xl font-semibold font-mono tabular-nums text-foreground">
                      {durationMins}{' '}
                      <span className="text-xs font-normal text-muted-foreground">minutes</span>
                    </span>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    The interviewer dynamically adapts difficulty and topics throughout your {durationMins}-minute time box and concludes cleanly when time is up.
                  </p>
                </div>
              )}
            </CardContent>
          </Card>

          <Card className="lg:col-span-5 shadow-none flex flex-col justify-between">
            <CardHeader className="pb-3">
              <CardTitle className="text-sm font-medium flex items-center gap-2">
                <Mic className="size-4 text-primary" />
                Voice &amp; Streaming Ready
              </CardTitle>
              <CardDescription className="text-xs leading-relaxed">
                Questions stream over WebSocket with automatic REST fallback. Answer by typing or browser voice dictation.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-2.5">
              {blockedForResumeGrill && (
                <div className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-foreground flex items-start gap-2">
                  <AlertCircle className="size-4 text-warning shrink-0 mt-0.5" />
                  <span>
                    Resume &amp; Project Deep-Dive requires an uploaded and analyzed resume. Use{' '}
                    <strong>Quick Upload PDF</strong> above or select another round.
                  </span>
                </div>
              )}
              {launchMode === 'loop' ? (
                <Button
                  onClick={handleStartLoop}
                  disabled={startingLoop || quickUploading}
                  className="w-full"
                >
                  {startingLoop ? (
                    <Loader2 className="size-4 animate-spin" />
                  ) : (
                    <ListChecks className="size-4" />
                  )}
                  {startingLoop ? 'Starting Onsite Loop…' : 'Start Full Onsite Loop'}
                  <ArrowRight className="size-4" />
                </Button>
              ) : (
                <Button
                  onClick={handleStart}
                  disabled={!selected || blockedForResumeGrill || quickUploading}
                  className="w-full"
                >
                  {selectedRound ? `Start ${selectedRound.title}` : 'Select a round'}
                  <ArrowRight className="size-4" />
                </Button>
              )}
            </CardContent>
          </Card>
        </section>

        {/* Alternative modes */}
        <Card className="shadow-none bg-muted/30">
          <CardContent className="py-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <BookOpen className="size-4 text-muted-foreground shrink-0" />
              <div className="text-xs">
                <p className="font-medium text-foreground">Looking for timed question-bank practice instead?</p>
                <p className="text-muted-foreground">
                  Practice fixed questions by topic (DSA, System Design, SQL, Python, JS) with instant AI grading.
                </p>
              </div>
            </div>
            <Button asChild variant="outline" size="sm" className="shrink-0">
              <Link to="/practice-interview">Open Practice Bank</Link>
            </Button>
          </CardContent>
        </Card>
      </div>
    </AppShell>
  );
}
