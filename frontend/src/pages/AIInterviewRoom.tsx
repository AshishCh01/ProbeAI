import { Suspense, lazy, useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import {
  Volume2,
  VolumeX,
  Clock,
  Mic,
  MicOff,
  Send,
  BarChart2,
  RefreshCcw,
  Wifi,
  WifiOff,
  AlertCircle,
  Square,
  CheckCircle2,
  ArrowUpRight,
  Cpu,
  FileText,
  History,
  ArrowRight,
  Loader2,
  Briefcase,
  Download,
  Code2,
  BookMarked,
  ChevronDown,
  ChevronUp,
  Activity,
  Lightbulb,
  SkipForward,
} from 'lucide-react';
import { toast } from 'sonner';
import {
  authFetch,
  ensureFreshAccessToken,
  getAccessToken,
  getWsUrl,
} from '@/services/api';
import { AppShell } from '@/components/layout/AppShell';
import { PageHeader, MetricCard, StatusBadge, ErrorState } from '@/components/shared';
import { AnswerCoachingActions } from '@/components/shared/AnswerCoachingActions';
import { DeliveryTelemetryStrip } from '@/components/interview/DeliveryTelemetryStrip';
import { LiveVoiceStage } from '@/components/interview/LiveVoiceStage';
import {
  SystemDesignWhiteboard,
  type DiagramSnapshot,
} from '@/components/interview/SystemDesignWhiteboard';
import { useSpeechDelivery } from '@/hooks/useSpeechDelivery';
import { useFacialPresence } from '@/hooks/useFacialPresence';
import { useGeminiLiveVoice, type LiveVoiceStatus } from '@/hooks/useGeminiLiveVoice';
import { downloadSessionExport } from '@/lib/interviewCoaching';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Textarea } from '@/components/ui/textarea';
import { Progress } from '@/components/ui/progress';
import { Separator } from '@/components/ui/separator';
import { cn } from '@/lib/utils';

const MonacoEditor = lazy(() => import('@monaco-editor/react'));

const CODE_TEMPLATES: Record<'python' | 'javascript' | 'typescript', string> = {
  python: 'def solve(*args):\n    # Write your approach here\n    pass\n',
  javascript: 'function solve(...args) {\n  // Write your approach here\n}\n',
  typescript: 'function solve(...args: unknown[]): unknown {\n  // Write your approach here\n  return null;\n}\n',
};

const ROUND_TITLES: Record<string, string> = {
  hr: 'HR Interview',
  technical: 'Technical Interview',
  behavioral: 'Behavioral Interview',
  dsa: 'DSA Round',
  system_design: 'System Design Round',
  resume_grill: 'Resume & Project Deep-Dive',
};

const EXPERIENCE_LABELS: Record<string, string> = {
  student_intern: 'Student / Intern',
  fresher: 'Fresher / New Grad',
  mid: 'Mid-Level (1–3 Yrs)',
  senior: 'Senior',
};

const MAX_WS_RECONNECTS = 3;

interface TranscriptMessage {
  role: 'ai' | 'user' | 'feedback' | 'hint';
  content?: string;
  qNum?: number;
  topic?: string;
  difficulty?: string;
  streaming?: boolean;
  score?: number;
  feedback?: string;
  strengths?: string[];
  improvements?: string[];
}

interface SummaryAnswer {
  question: string;
  answer: string;
  score: number;
  feedback: string;
  strengths: string[];
  improvements: string[];
  topic?: string | null;
  difficulty?: string | null;
  delivery_metrics?: {
    wpm?: number;
    filler_count?: number;
    avg_pause_secs?: number;
    composure_score?: number;
  } | null;
}

interface DeliverySummary {
  sample_count: number;
  content_score: number;
  delivery_score: number;
  avg_wpm: number;
  total_fillers: number;
  avg_pause_secs: number;
  avg_composure_score: number | null;
}

interface StarStoryRef {
  id: string;
  title: string;
  competency: string;
  situation: string;
  task: string;
  action: string;
  result: string;
  impact_metrics?: string;
}

interface InterviewSummary {
  session_id: string;
  status: string;
  total_questions: number;
  avg_score: number;
  duration_secs: number;
  answers: SummaryAnswer[];
  difficulty_history: string[];
  action_history: string[];
  topics_covered: Record<string, number>;
  final_difficulty?: string;
  delivery_summary?: DeliverySummary | null;
  covered_competencies?: string[];
}

interface LoopRound {
  round_index: number;
  round_type: string;
  max_questions: number;
  status: 'pending' | 'active' | 'completed';
  session_id?: string | null;
  avg_score?: number | null;
  final_difficulty?: string | null;
}

interface LoopPacket {
  overall: number;
  verdict: string;
  competencies: Record<string, number>;
  rounds: Array<{ round_index: number; round_type: string; avg_score: number }>;
  strengths: string[];
  gaps: string[];
  committee_summary?: string | null;
}

interface LoopState {
  loop_id: string;
  target_company?: string | null;
  target_role?: string | null;
  experience_level: string;
  use_resume?: boolean;
  resume_id?: string | null;
  job_description?: string | null;
  rounds: LoopRound[];
  current_round_index: number;
  status: 'active' | 'completed';
  hiring_packet?: LoopPacket | null;
}

function diffTone(d?: string | null): 'success' | 'warning' | 'danger' | 'neutral' {
  const val = (d || '').toLowerCase();
  if (val.includes('easy') || val.includes('beginner')) return 'success';
  if (val.includes('hard') || val.includes('advanced')) return 'danger';
  if (val.includes('medium') || val.includes('intermediate')) return 'warning';
  return 'neutral';
}

function scoreTone(score: number): 'success' | 'warning' | 'danger' {
  if (score >= 70) return 'success';
  if (score >= 45) return 'warning';
  return 'danger';
}

function formatDuration(secs: number): string {
  const m = String(Math.floor(secs / 60)).padStart(2, '0');
  const s = String(secs % 60).padStart(2, '0');
  return `${m}:${s}`;
}

function AIInterviewRoomContent() {
  const { roundType = 'technical' } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const location = useLocation();
  const initialMode = searchParams.get('mode') === 'timed' ? 'timed' : 'questions';
  const durationMins = Math.min(90, Math.max(5, parseInt(searchParams.get('duration') || '30', 10) || 30));
  const initialMaxQ = Math.min(20, Math.max(1, parseInt(searchParams.get('questions') || '5', 10) || 5));
  const company = searchParams.get('company');
  const role = searchParams.get('role');
  const initialDifficulty = searchParams.get('difficulty');
  const initialExperienceLevel = searchParams.get('experience_level') || 'fresher';
  const useResumeParam = searchParams.get('use_resume') !== 'false';
  const resumeIdParam = searchParams.get('resume_id');
  const locationState = location.state as { jobDescription?: string; initialSession?: any } | null;
  const jobDescriptionParam =
    (locationState?.jobDescription ||
      searchParams.get('job_description') ||
      '').trim();
  const initialLoopSession = locationState?.initialSession;
  const customSkillsParam = (searchParams.get('custom_skills') || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  const customSkillsKey = customSkillsParam.join(',');
  const forceRest = searchParams.get('transport') === 'rest';
  const loopId = searchParams.get('loopId');
  const existingSessionId = searchParams.get('sessionId');
  const navigate = useNavigate();

  const [sessionId, setSessionId] = useState<string | null>(null);
  const [sessionCompany, setSessionCompany] = useState<string | null>(company);
  const [sessionRole, setSessionRole] = useState<string | null>(role);
  const [sessionMode, setSessionMode] = useState<'questions' | 'timed'>(initialMode);
  const [sessionMaxQ, setSessionMaxQ] = useState<number>(initialMaxQ);
  const [sessionDurationMins, setSessionDurationMins] = useState<number>(durationMins);
  const [deadlineTs, setDeadlineTs] = useState<number | null>(null);
  const [messages, setMessages] = useState<TranscriptMessage[]>([]);
  const [qNum, setQNum] = useState(0);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [statusText, setStatusText] = useState('');
  const [errorMsg, setErrorMsg] = useState('');
  const [speaking, setSpeaking] = useState(false);
  const [timer, setTimer] = useState(0);
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));
  const [finished, setFinished] = useState(false);
  const [results, setResults] = useState<InterviewSummary | null>(null);
  const [exportingFmt, setExportingFmt] = useState<'pdf' | 'md' | null>(null);
  const [ttsEnabled, setTtsEnabled] = useState(false);
  const [loopState, setLoopState] = useState<LoopState | null>(null);
  const [advancingLoop, setAdvancingLoop] = useState(false);
  const [liveMode, setLiveMode] = useState<'standard' | 'live'>('standard');
  const [liveAvailable, setLiveAvailable] = useState(false);
  const [liveStatus, setLiveStatus] = useState<LiveVoiceStatus>('idle');
  const [liveCandidateText, setLiveCandidateText] = useState('');
  const [liveInterviewerText, setLiveInterviewerText] = useState('');

  // Unified technical & delivery workspace state
  const [codeLang, setCodeLang] = useState<'python' | 'javascript' | 'typescript'>('python');
  const [codeValue, setCodeValue] = useState(CODE_TEMPLATES.python);
  const [diagramSnapshot, setDiagramSnapshot] = useState<DiagramSnapshot | null>(null);
  const [starStories, setStarStories] = useState<StarStoryRef[]>([]);
  const [storiesOpen, setStoriesOpen] = useState(true);
  const [expandedStoryId, setExpandedStoryId] = useState<string | null>(null);

  const speech = useSpeechDelivery({
    onFinalSegment: (text) => {
      setInput((prev) => (prev ? `${prev.trimEnd()} ${text}` : text));
    },
  });
  const facial = useFacialPresence();

  // Agent state displayed in panel
  const [currentTopic, setCurrentTopic] = useState('');
  const [currentDifficulty, setCurrentDifficulty] = useState(initialDifficulty || 'medium');
  const [lastAction, setLastAction] = useState('start');
  const [agentNote, setAgentNote] = useState('Initializing session');
  const [streak, setStreak] = useState({ good: 0, weak: 0 });
  const [hasResume, setHasResume] = useState(false);
  const [hasJobDescription, setHasJobDescription] = useState(Boolean(jobDescriptionParam));
  const [memoryWeakTopics, setMemoryWeakTopics] = useState<string[]>([]);
  const [resumeSource, setResumeSource] = useState<'resume' | 'custom_skills' | 'none'>('none');
  const [experienceLevel, setExperienceLevel] = useState(initialExperienceLevel);
  const [wsStatus, setWsStatus] = useState<'connecting' | 'connected' | 'reconnecting' | 'rest_fallback'>(
    forceRest ? 'rest_fallback' : 'connecting',
  );

  const chatRef = useRef<HTMLDivElement | null>(null);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reconnectAttemptsRef = useRef(0);
  const authRetriedRef = useRef(false);
  const startedRef = useRef(false);
  const finishedRef = useRef(false);
  const unmountedRef = useRef(false);
  const streamingRef = useRef(false);
  const pendingCommandRef = useRef<'hint' | 'skip_topic' | null>(null);
  const qNumRef = useRef(0);
  const liveStartedRef = useRef(false);
  const autoEndedRef = useRef(false);
  const endEarlyRef = useRef<() => Promise<void>>(async () => {});

  useEffect(() => {
    finishedRef.current = finished;
  }, [finished]);

  useEffect(() => {
    qNumRef.current = qNum;
  }, [qNum]);

  useEffect(() => {
    unmountedRef.current = false;
    timerRef.current = setInterval(() => {
      setTimer((t) => t + 1);
      setNowSec(Math.floor(Date.now() / 1000));
    }, 1000);
    return () => {
      unmountedRef.current = true;
      if (timerRef.current) clearInterval(timerRef.current);
      if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
      window.speechSynthesis?.cancel();
      if (wsRef.current) {
        wsRef.current.onclose = null;
        wsRef.current.close();
      }
    };
  }, []);

  useEffect(() => {
    if (roundType !== 'behavioral') return;
    authFetch('/stories')
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (Array.isArray(data?.stories)) {
          setStarStories(data.stories);
        }
      })
      .catch(() => {});
  }, [roundType]);

  useEffect(() => {
    authFetch('/ai-interview/capabilities')
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => setLiveAvailable(Boolean(data?.live_voice_available)))
      .catch(() => setLiveAvailable(false));
  }, []);

  useEffect(() => {
    chatRef.current?.scrollTo({ top: chatRef.current.scrollHeight, behavior: 'smooth' });
  }, [messages, statusText, loading]);

  const speak = useCallback(
    (text: string) => {
      if (!ttsEnabled || !window.speechSynthesis || !text) return;
      window.speechSynthesis.cancel();
      const utt = new SpeechSynthesisUtterance(text);
      utt.rate = 0.96;
      utt.pitch = 1;
      utt.onstart = () => setSpeaking(true);
      utt.onend = () => setSpeaking(false);
      utt.onerror = () => setSpeaking(false);
      window.speechSynthesis.speak(utt);
    },
    [ttsEnabled],
  );

  const toggleMic = () => {
    if (liveMode === 'live') {
      return;
    }
    if (speech.listening) {
      speech.stopListening();
    } else {
      speech.startListening();
    }
  };

  const loadLoopState = useCallback(async () => {
    if (!loopId) return null;
    try {
      const res = await authFetch(`/ai-interview/loops/${encodeURIComponent(loopId)}`);
      if (!res.ok) return null;
      const data = (await res.json()) as LoopState;
      setLoopState(data);
      const matchedRound =
        (existingSessionId
          ? data.rounds?.find((r) => r.session_id === existingSessionId)
          : undefined) || data.rounds?.[data.current_round_index];
      if (typeof matchedRound?.max_questions === 'number' && matchedRound.max_questions > 0) {
        setSessionMaxQ(matchedRound.max_questions);
      }
      return data;
    } catch {
      return null;
    }
  }, [loopId, existingSessionId]);

  const applySummary = useCallback((summary: InterviewSummary) => {
    setResults(summary);
    setFinished(true);
    setLoading(false);
    setStatusText('');
    if (loopId) void loadLoopState();
    if (timerRef.current) clearInterval(timerRef.current);
    if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
    if (wsRef.current) {
      wsRef.current.onclose = null;
      wsRef.current.close();
      wsRef.current = null;
    }
  }, [loopId, loadLoopState]);

  const applySessionSnapshot = useCallback(
    (ev: any) => {
      if (!ev || typeof ev !== 'object') return;
      if (ev.target_company) setSessionCompany(ev.target_company);
      if (ev.target_role) setSessionRole(ev.target_role);
      if (ev.topic) setCurrentTopic(ev.topic);
      if (ev.difficulty) setCurrentDifficulty(ev.difficulty);
      if (ev.action) setLastAction(ev.action);
      if (ev.action_reason) setAgentNote(ev.action_reason);
      if (ev.streak) setStreak(ev.streak);
      if (ev.question_number) setQNum(ev.question_number);
      if (typeof ev.max_questions === 'number' && ev.max_questions > 0) {
        setSessionMaxQ(ev.max_questions);
      }
      if (ev.mode === 'timed' || ev.mode === 'questions') setSessionMode(ev.mode);
      if (typeof ev.duration_mins === 'number') setSessionDurationMins(ev.duration_mins);
      if (typeof ev.deadline_ts === 'number') setDeadlineTs(ev.deadline_ts);
      if (ev.experience_level) setExperienceLevel(ev.experience_level);
      if (typeof ev.has_resume === 'boolean') setHasResume(ev.has_resume);
      if (typeof ev.has_job_description === 'boolean') setHasJobDescription(ev.has_job_description);
      if (Array.isArray(ev.memory_weak_topics)) setMemoryWeakTopics(ev.memory_weak_topics);
      if (ev.resume_source === 'resume' || ev.resume_source === 'custom_skills' || ev.resume_source === 'none') {
        setResumeSource(ev.resume_source);
      }

      if (ev.status === 'completed' && ev.summary) {
        applySummary(ev.summary);
        return;
      }

      if (Array.isArray(ev.messages) && ev.messages.length > 0) {
        let aiIdx = 0;
        const restored: TranscriptMessage[] = ev.messages.map((m: any) => {
          if (m.role === 'ai') {
            aiIdx += 1;
            return { ...m, qNum: aiIdx };
          }
          return m;
        });
        setMessages((prev) => (restored.length > prev.length ? restored : prev));
        setLoading(false);
        setStatusText('');
        streamingRef.current = false;
      }
    },
    [applySummary],
  );

  const connectWebSocket = useCallback(
    (sid: string) => {
      if (forceRest || !sid || unmountedRef.current || finishedRef.current) return;

      if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
      if (wsRef.current) {
        wsRef.current.onclose = null;
        wsRef.current.close();
      }

      setWsStatus(reconnectAttemptsRef.current > 0 ? 'reconnecting' : 'connecting');

      let ws: WebSocket;
      try {
        ws = new WebSocket(getWsUrl(`/ws/ai-interview/${sid}`));
      } catch {
        setWsStatus('rest_fallback');
        return;
      }
      wsRef.current = ws;

      ws.onopen = () => {
        const token = getAccessToken();
        ws.send(JSON.stringify({ type: 'auth', token }));
      };

      ws.onmessage = async (event) => {
        let ev: any;
        try {
          ev = JSON.parse(event.data);
        } catch {
          return;
        }

        if (ev.type === 'session_state') {
          reconnectAttemptsRef.current = 0;
          authRetriedRef.current = false;
          setWsStatus('connected');
          setErrorMsg('');
          applySessionSnapshot(ev);
          return;
        }

        if (ev.type === 'status') {
          setStatusText(ev.message || 'Thinking…');
          return;
        }

        if (ev.type === 'feedback') {
          setMessages((prev) => [
            ...prev,
            {
              role: 'feedback',
              score: ev.score,
              feedback: ev.feedback,
              strengths: ev.strengths || [],
              improvements: ev.improvements || [],
            },
          ]);
          return;
        }

        if (ev.type === 'decision') {
          if (ev.topic) setCurrentTopic(ev.topic);
          if (ev.difficulty) setCurrentDifficulty(ev.difficulty);
          if (ev.action) setLastAction(ev.action);
          if (ev.action_reason) setAgentNote(ev.action_reason);
          if (ev.streak) setStreak(ev.streak);
          return;
        }

        if (ev.type === 'hint') {
          pendingCommandRef.current = null;
          setLoading(false);
          setStatusText('');
          setLastAction('hint');
          setAgentNote(`Hint provided on ${ev.topic || 'current topic'}`);
          setMessages((prev) => [
            ...prev,
            {
              role: 'hint',
              content: ev.hint,
              qNum: ev.question_number || qNumRef.current,
              topic: ev.topic,
            },
          ]);
          return;
        }

        if (ev.type === 'token') {
          const chunk = ev.token || '';
          if (!chunk) return;
          setStatusText('');
          setMessages((prev) => {
            if (streamingRef.current && prev.length > 0 && prev[prev.length - 1].streaming) {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              updated[updated.length - 1] = { ...last, content: (last.content || '') + chunk };
              return updated;
            }
            streamingRef.current = true;
            const streamQNum =
              pendingCommandRef.current === 'skip_topic'
                ? qNumRef.current
                : qNumRef.current + 1;
            return [
              ...prev,
              {
                role: 'ai',
                content: chunk,
                qNum: streamQNum,
                streaming: true,
              },
            ];
          });
          return;
        }

        if (ev.type === 'question_done') {
          pendingCommandRef.current = null;
          setLoading(false);
          setStatusText('');
          streamingRef.current = false;

          if (ev.topic) setCurrentTopic(ev.topic);
          if (ev.difficulty) setCurrentDifficulty(ev.difficulty);
          if (ev.action) setLastAction(ev.action);
          if (ev.action_reason) setAgentNote(ev.action_reason);
          if (ev.streak) setStreak(ev.streak);

          if (ev.should_end) {
            if (ev.summary) {
              applySummary(ev.summary);
            } else {
              const endRes = await authFetch('/ai-interview/end', {
                method: 'POST',
                body: JSON.stringify({ session_id: sid }),
              });
              if (endRes.ok) applySummary(await endRes.json());
            }
            return;
          }

          const nextNum = ev.question_number || qNumRef.current + 1;
          setQNum(nextNum);
          setMessages((prev) => {
            if (prev.length > 0 && prev[prev.length - 1].streaming) {
              const updated = [...prev];
              updated[updated.length - 1] = {
                role: 'ai',
                content: ev.question,
                qNum: nextNum,
                topic: ev.topic,
                difficulty: ev.difficulty,
                streaming: false,
              };
              return updated;
            }
            return [
              ...prev,
              {
                role: 'ai',
                content: ev.question,
                qNum: nextNum,
                topic: ev.topic,
                difficulty: ev.difficulty,
              },
            ];
          });
          speak(ev.question);
          return;
        }

        if (ev.type === 'error') {
          if (ev.code === 'unauthorized' && !authRetriedRef.current) {
            authRetriedRef.current = true;
            const fresh = await ensureFreshAccessToken();
            if (fresh) {
              connectWebSocket(sid);
              return;
            }
          }
          pendingCommandRef.current = null;
          setErrorMsg(ev.message || 'WebSocket error occurred.');
          setLoading(false);
          setStatusText('');
          streamingRef.current = false;
        }
      };

      ws.onerror = () => {
        // onclose handles reconnect / fallback cleanly
      };

      ws.onclose = () => {
        if (unmountedRef.current || finishedRef.current) return;
        if (reconnectAttemptsRef.current < MAX_WS_RECONNECTS) {
          const attempt = reconnectAttemptsRef.current + 1;
          reconnectAttemptsRef.current = attempt;
          setWsStatus('reconnecting');
          reconnectTimerRef.current = setTimeout(() => {
            connectWebSocket(sid);
          }, attempt * 1500);
        } else {
          setWsStatus('rest_fallback');
        }
      };
    },
    [applySessionSnapshot, applySummary, forceRest, speak],
  );

  const liveVoice = useGeminiLiveVoice({
    onCandidateTranscript: (text, final) => {
      setLiveCandidateText(final ? '' : text);
      if (final) {
        setMessages((prev) => [
          ...prev,
          { role: 'user', content: text, qNum: qNumRef.current },
        ]);
      }
    },
    onInterviewerTranscript: (text, final) => {
      setLiveInterviewerText(final ? text : text);
    },
    onInterruption: () => {
      setLiveStatus('interrupted');
      setStatusText('Candidate interrupted interviewer');
    },
    onFallback: (message) => {
      setLiveMode('standard');
      setErrorMsg(message);
      setWsStatus('connecting');
    },
    onStatus: (status) => setLiveStatus(status),
    onServerEvent: (event) => {
      if (event.type === 'hint') {
        setLoading(false);
        setStatusText('');
        setLastAction('hint');
        setAgentNote(`Hint provided on ${event.topic || 'current topic'}`);
        setMessages((prev) => [
          ...prev,
          {
            role: 'hint',
            content: event.hint,
            qNum: event.question_number || qNumRef.current,
            topic: event.topic,
          },
        ]);
        return;
      }
      if (event.type === 'feedback') {
        setMessages((prev) => [
          ...prev,
          {
            role: 'feedback',
            score: event.score,
            feedback: event.feedback,
            strengths: event.strengths || [],
            improvements: event.improvements || [],
          },
        ]);
        return;
      }
      if (event.type === 'question_done') {
        setLoading(false);
        setStatusText('');
        if (event.topic) setCurrentTopic(event.topic);
        if (event.difficulty) setCurrentDifficulty(event.difficulty);
        if (event.action) setLastAction(event.action);
        if (event.should_end) {
          if (event.summary) applySummary(event.summary);
          return;
        }
        if (event.question) {
          const nextNum = event.question_number || qNumRef.current + 1;
          setQNum(nextNum);
          setLiveCandidateText('');
          setMessages((prev) => [
            ...prev,
            {
              role: 'ai',
              content: event.question,
              qNum: nextNum,
              topic: event.topic,
              difficulty: event.difficulty,
            },
          ]);
        }
        return;
      }
      if (event.type === 'interrupted') {
        setLiveStatus('interrupted');
        setStatusText('Interruption / barge-in detected');
      }
    },
  });

  useEffect(() => {
    if (finished) {
      liveStartedRef.current = false;
      liveVoice.stop();
    }
  }, [finished, liveVoice.stop]);

  useEffect(() => {
    if (liveMode === 'live') {
      if (!sessionId || !liveAvailable || liveStartedRef.current) return;
      liveStartedRef.current = true;
      speech.stopListening();
      if (wsRef.current) {
        wsRef.current.onclose = null;
        wsRef.current.close();
        wsRef.current = null;
      }
      void liveVoice.start(sessionId);
    } else {
      const wasLive = liveStartedRef.current;
      liveStartedRef.current = false;
      liveVoice.stop();
      if (wasLive && sessionId) connectWebSocket(sessionId);
    }
  }, [liveMode, liveAvailable, sessionId, liveVoice.start, liveVoice.stop, connectWebSocket, speech.stopListening]);

  const startSession = useCallback(async () => {
    setLoading(true);
    setErrorMsg('');
    setStatusText('Starting adaptive interview…');
    try {
      if (existingSessionId) {
        setSessionId(existingSessionId);
        setSessionMode(initialMode);
        const loopPromise = loopId ? loadLoopState() : Promise.resolve(null);
        if (initialLoopSession && initialLoopSession.session_id === existingSessionId) {
          setQNum(initialLoopSession.question_number || 1);
          setCurrentTopic(initialLoopSession.topic || '');
          setCurrentDifficulty(initialLoopSession.difficulty || initialDifficulty || 'medium');
          setLastAction(initialLoopSession.action || 'start');
          setAgentNote(initialLoopSession.action_reason || 'Opening question');
          setStreak(initialLoopSession.streak || { good: 0, weak: 0 });
          setHasResume(Boolean(initialLoopSession.has_resume));
          if (typeof initialLoopSession.has_job_description === 'boolean') {
            setHasJobDescription(initialLoopSession.has_job_description);
          }
          if (Array.isArray(initialLoopSession.memory_weak_topics)) {
            setMemoryWeakTopics(initialLoopSession.memory_weak_topics);
          }
          setResumeSource(
            initialLoopSession.resume_source === 'resume' || initialLoopSession.resume_source === 'custom_skills'
              ? initialLoopSession.resume_source
              : initialLoopSession.has_resume
                ? 'resume'
                : 'none',
          );
          if (initialLoopSession.experience_level) {
            setExperienceLevel(initialLoopSession.experience_level);
          }
          if (initialLoopSession.question) {
            setMessages([
              {
                role: 'ai',
                content: initialLoopSession.question,
                qNum: initialLoopSession.question_number || 1,
                topic: initialLoopSession.topic,
                difficulty: initialLoopSession.difficulty,
              },
            ]);
            speak(initialLoopSession.question);
          }
        } else {
          const snapRes = await authFetch(
            `/ai-interview/sessions/${encodeURIComponent(existingSessionId)}`,
          );
          if (!snapRes.ok) {
            const err = await snapRes.json().catch(() => ({}));
            throw new Error(err.detail || `Failed to load interview session (${snapRes.status})`);
          }
          const snapData = await snapRes.json();
          applySessionSnapshot(snapData);
        }
        await loopPromise;
        setLoading(false);
        setStatusText('');
        if (!forceRest) {
          connectWebSocket(existingSessionId);
        } else {
          setWsStatus('rest_fallback');
        }
        return;
      }

      const res = await authFetch('/ai-interview/start', {
        method: 'POST',
        body: JSON.stringify({
          round_type: roundType,
          target_company: company,
          target_role: role,
          difficulty: initialDifficulty,
          max_questions: initialMode === 'timed' ? 20 : initialMaxQ,
          mode: initialMode,
          ...(initialMode === 'timed' ? { duration_mins: durationMins } : {}),
          use_resume: useResumeParam,
          ...(resumeIdParam ? { resume_id: resumeIdParam } : {}),
          experience_level: initialExperienceLevel,
          ...(customSkillsParam.length > 0 ? { custom_skills: customSkillsParam } : {}),
          ...(jobDescriptionParam ? { job_description: jobDescriptionParam } : {}),
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `Failed to start interview (${res.status})`);
      }
      const data = await res.json();
      setSessionId(data.session_id);
      const nextParams = new URLSearchParams(searchParams);
      nextParams.set('sessionId', data.session_id);
      setSearchParams(nextParams, { replace: true, state: location.state });
      setQNum(data.question_number || 1);
      setSessionMode(data.mode === 'timed' ? 'timed' : 'questions');
      if (typeof data.duration_mins === 'number') setSessionDurationMins(data.duration_mins);
      if (typeof data.deadline_ts === 'number') {
        setDeadlineTs(data.deadline_ts);
      } else if (initialMode === 'timed') {
        setDeadlineTs(Math.floor(Date.now() / 1000) + durationMins * 60);
      }
      setCurrentTopic(data.topic || '');
      setCurrentDifficulty(data.difficulty || initialDifficulty || 'medium');
      setLastAction(data.action || 'start');
      setAgentNote(data.action_reason || 'Opening question');
      setStreak(data.streak || { good: 0, weak: 0 });
      setHasResume(Boolean(data.has_resume));
      if (typeof data.has_job_description === 'boolean') setHasJobDescription(data.has_job_description);
      if (Array.isArray(data.memory_weak_topics)) setMemoryWeakTopics(data.memory_weak_topics);
      setResumeSource(
        data.resume_source === 'resume' || data.resume_source === 'custom_skills'
          ? data.resume_source
          : data.has_resume
            ? 'resume'
            : 'none',
      );
      if (data.experience_level) setExperienceLevel(data.experience_level);
      setMessages([
        {
          role: 'ai',
          content: data.question,
          qNum: 1,
          topic: data.topic,
          difficulty: data.difficulty,
        },
      ]);
      setLoading(false);
      setStatusText('');
      speak(data.question);
      if (!forceRest) {
        connectWebSocket(data.session_id);
      } else {
        setWsStatus('rest_fallback');
      }
    } catch (err: any) {
      setErrorMsg(err?.message || 'Could not start interview.');
      setLoading(false);
      setStatusText('');
    }
  }, [
    roundType,
    company,
    role,
    initialDifficulty,
    initialMaxQ,
    initialMode,
    durationMins,
    useResumeParam,
    resumeIdParam,
    initialExperienceLevel,
    customSkillsKey,
    jobDescriptionParam,
    initialLoopSession,
    applySessionSnapshot,
    speak,
    forceRest,
    connectWebSocket,
    loopId,
    existingSessionId,
    loadLoopState,
    searchParams,
    setSearchParams,
    location.state,
  ]);

  useEffect(() => {
    if (startedRef.current) return;
    startedRef.current = true;
    startSession();
  }, [startSession]);

  const buildTurnAttachments = () => {
    const turnSnap = speech.getTurnSnapshot();
    const hasSpeech = turnSnap.word_count > 0;
    const hasCam = facial.streaming || facial.composureScore !== null;
    const delivery_metrics =
      hasSpeech || hasCam
        ? {
            ...(hasSpeech
              ? {
                  wpm: turnSnap.wpm,
                  filler_count: turnSnap.filler_count,
                  pause_count: turnSnap.pause_count,
                  avg_pause_secs: turnSnap.avg_pause_secs,
                  word_count: turnSnap.word_count,
                }
              : {}),
            ...(facial.composureScore !== null ? { composure_score: facial.composureScore } : {}),
          }
        : undefined;

    const code_snapshot =
      roundType === 'dsa' && codeValue.trim() ? codeValue : undefined;
    const code_language = roundType === 'dsa' ? codeLang : undefined;
    const diagram_snapshot =
      roundType === 'system_design' && diagramSnapshot ? diagramSnapshot : undefined;

    return { delivery_metrics, code_snapshot, code_language, diagram_snapshot };
  };

  const submitViaRest = async (
    answerText: string,
    attachments: ReturnType<typeof buildTurnAttachments>,
  ) => {
    setStatusText('Evaluating answer via REST…');
    try {
      const res = await authFetch('/ai-interview/respond', {
        method: 'POST',
        body: JSON.stringify({
          session_id: sessionId,
          answer: answerText,
          ...(attachments.delivery_metrics ? { delivery_metrics: attachments.delivery_metrics } : {}),
          ...(attachments.code_snapshot ? { code_snapshot: attachments.code_snapshot } : {}),
          ...(attachments.code_language ? { code_language: attachments.code_language } : {}),
          ...(attachments.diagram_snapshot ? { diagram_snapshot: attachments.diagram_snapshot } : {}),
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `Failed to submit answer (${res.status})`);
      }
      const data = await res.json();

      setMessages((prev) => [
        ...prev,
        {
          role: 'feedback',
          score: data.score,
          feedback: data.feedback,
          strengths: data.strengths || [],
          improvements: data.improvements || [],
        },
      ]);

      if (data.topic) setCurrentTopic(data.topic);
      if (data.difficulty) setCurrentDifficulty(data.difficulty);
      if (data.action) setLastAction(data.action);
      if (data.action_reason) setAgentNote(data.action_reason);
      if (data.streak) setStreak(data.streak);

      if (data.should_end) {
        if (data.summary) {
          applySummary(data.summary);
        } else {
          const endRes = await authFetch('/ai-interview/end', {
            method: 'POST',
            body: JSON.stringify({ session_id: sessionId }),
          });
          if (endRes.ok) applySummary(await endRes.json());
        }
      } else {
        const nextNum = data.question_number || qNum + 1;
        setQNum(nextNum);
        setMessages((prev) => [
          ...prev,
          {
            role: 'ai',
            content: data.next_question,
            qNum: nextNum,
            topic: data.topic,
            difficulty: data.difficulty,
          },
        ]);
        speak(data.next_question);
      }
    } catch (err: any) {
      setErrorMsg(err?.message || 'Failed to submit answer.');
    } finally {
      setLoading(false);
      setStatusText('');
    }
  };

  const submitAnswer = async (overrideAnswer?: string) => {
    const rawText = typeof overrideAnswer === 'string' ? overrideAnswer : input;
    if (!rawText.trim() || loading || !sessionId) return;
    if (speech.listening) {
      speech.stopListening();
    }
    window.speechSynthesis?.cancel();

    const answerText = rawText.trim();
    if (liveMode === 'live' && liveVoice.sendTextAnswer(answerText)) {
      setErrorMsg('');
      if (typeof overrideAnswer !== 'string') {
        setInput('');
      }
      return;
    }

    const attachments = buildTurnAttachments();
    setErrorMsg('');
    setMessages((prev) => [...prev, { role: 'user', content: answerText }]);
    if (typeof overrideAnswer !== 'string') {
      setInput('');
    }
    speech.resetMetrics();
    facial.resetTimeline();
    setLoading(true);
    streamingRef.current = false;

    const ws = wsRef.current;
    if (!forceRest && ws && ws.readyState === WebSocket.OPEN) {
      try {
        setStatusText('Evaluating answer…');
        ws.send(
          JSON.stringify({
            type: 'answer',
            answer: answerText,
            ...(attachments.delivery_metrics ? { delivery_metrics: attachments.delivery_metrics } : {}),
            ...(attachments.code_snapshot ? { code_snapshot: attachments.code_snapshot } : {}),
            ...(attachments.code_language ? { code_language: attachments.code_language } : {}),
            ...(attachments.diagram_snapshot ? { diagram_snapshot: attachments.diagram_snapshot } : {}),
          }),
        );
        return;
      } catch {
        setWsStatus('rest_fallback');
      }
    }

    await submitViaRest(answerText, attachments);
  };

  const sendCommand = async (command: 'hint' | 'skip_topic') => {
    if (loading || !sessionId || finished) return;
    window.speechSynthesis?.cancel();
    setErrorMsg('');
    setLoading(true);
    streamingRef.current = false;
    pendingCommandRef.current = command;
    setStatusText(command === 'hint' ? 'Generating targeted hint…' : 'Switching to next topic…');

    if (liveMode === 'live' && liveVoice.sendCommand(command)) {
      return;
    }

    const attachments = buildTurnAttachments();
    const ws = wsRef.current;
    if (!forceRest && ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(
          JSON.stringify({
            type: 'command',
            command,
            ...(attachments.code_snapshot ? { code_snapshot: attachments.code_snapshot } : {}),
            ...(attachments.code_language ? { code_language: attachments.code_language } : {}),
            ...(attachments.diagram_snapshot ? { diagram_snapshot: attachments.diagram_snapshot } : {}),
          }),
        );
        return;
      } catch {
        setWsStatus('rest_fallback');
      }
    }

    try {
      const res = await authFetch('/ai-interview/command', {
        method: 'POST',
        body: JSON.stringify({
          session_id: sessionId,
          command,
          ...(attachments.code_snapshot ? { code_snapshot: attachments.code_snapshot } : {}),
          ...(attachments.code_language ? { code_language: attachments.code_language } : {}),
          ...(attachments.diagram_snapshot ? { diagram_snapshot: attachments.diagram_snapshot } : {}),
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `Command failed (${res.status})`);
      }
      const data = await res.json();
      if (command === 'hint') {
        setLastAction('hint');
        setAgentNote(`Hint provided on ${data.topic || currentTopic || 'current topic'}`);
        setMessages((prev) => [
          ...prev,
          {
            role: 'hint',
            content: data.hint,
            qNum: data.question_number || qNum,
            topic: data.topic,
          },
        ]);
      } else {
        if (data.topic) setCurrentTopic(data.topic);
        if (data.difficulty) setCurrentDifficulty(data.difficulty);
        if (data.action) setLastAction(data.action);
        if (data.action_reason) setAgentNote(data.action_reason);
        if (data.streak) setStreak(data.streak);
        const nextNum = data.question_number || qNum;
        setQNum(nextNum);
        setMessages((prev) => [
          ...prev,
          {
            role: 'ai',
            content: data.next_question,
            qNum: nextNum,
            topic: data.topic,
            difficulty: data.difficulty,
          },
        ]);
        speak(data.next_question);
      }
    } catch (err: any) {
      setErrorMsg(err?.message || 'Failed to execute command.');
    } finally {
      pendingCommandRef.current = null;
      setLoading(false);
      setStatusText('');
    }
  };

  const endEarly = async () => {
    if (!sessionId || loading) return;
    window.speechSynthesis?.cancel();
    setLoading(true);
    setStatusText('Finalizing session summary…');
    if (liveMode === 'live' && liveVoice.endSession()) {
      return;
    }
    const ws = wsRef.current;
    if (!forceRest && ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({ type: 'end' }));
        return;
      } catch {
        // fall through to REST
      }
    }
    try {
      const endRes = await authFetch('/ai-interview/end', {
        method: 'POST',
        body: JSON.stringify({ session_id: sessionId }),
      });
      if (!endRes.ok) throw new Error(`Could not end interview (${endRes.status})`);
      applySummary(await endRes.json());
    } catch (err: any) {
      setErrorMsg(err?.message || 'Could not finalize interview.');
      setLoading(false);
      setStatusText('');
    }
  };
  endEarlyRef.current = endEarly;

  useEffect(() => {
    if (
      sessionMode !== 'timed' ||
      deadlineTs === null ||
      !sessionId ||
      finished ||
      loading ||
      autoEndedRef.current
    ) {
      return;
    }
    if (nowSec >= deadlineTs) {
      autoEndedRef.current = true;
      toast.info('Time is up — wrapping up your interview.');
      void endEarlyRef.current();
    }
  }, [sessionMode, deadlineTs, nowSec, sessionId, finished, loading]);

  const advanceLoop = async () => {
    if (!loopId || advancingLoop) return;
    setAdvancingLoop(true);
    setErrorMsg('');
    try {
      const res = await authFetch(`/ai-interview/loops/${encodeURIComponent(loopId)}/next-round`, {
        method: 'POST',
      });
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error(data?.detail || `Could not advance loop (${res.status})`);

      setLoopState(data.loop);
      if (data.finished) {
        setLoopState(data.loop);
        toast.success(`Hiring packet complete: ${data.hiring_packet?.verdict || 'Ready'}`);
        return;
      }

      const nextSession = data.next_session;
      const nextRound = data.loop.rounds[data.loop.current_round_index];
      const params = new URLSearchParams({
        loopId,
        sessionId: nextSession.session_id || nextRound.session_id,
        mode: 'questions',
        questions: String(nextRound.max_questions || sessionMaxQ),
        experience_level: data.loop.experience_level || 'fresher',
      });
      if (data.loop.target_company) params.set('company', data.loop.target_company);
      if (data.loop.target_role) params.set('role', data.loop.target_role);
      if (data.loop.resume_id) params.set('resume_id', data.loop.resume_id);
      if (data.loop.use_resume !== undefined) params.set('use_resume', String(data.loop.use_resume));
      navigate(`/ai-interview/${nextRound.round_type}?${params.toString()}`, {
        state: {
          ...(data.loop.job_description ? { jobDescription: data.loop.job_description } : {}),
          ...(nextSession ? { initialSession: nextSession } : {}),
        },
      });
    } catch (err: any) {
      setErrorMsg(err?.message || 'Could not advance the onsite loop.');
    } finally {
      setAdvancingLoop(false);
    }
  };

  const exportLoopPacket = async (format: 'pdf' | 'md') => {
    if (!loopId || exportingFmt) return;
    setExportingFmt(format);
    try {
      const res = await authFetch(
        `/ai-interview/loops/${encodeURIComponent(loopId)}/export?format=${format}`,
      );
      if (!res.ok) {
        const err = await res.json().catch(() => null);
        throw new Error(err?.detail || `Failed to export hiring packet (${res.status})`);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = `probeai-hiring-loop-${loopId.slice(-6)}.${format}`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
      toast.success(`Exported hiring packet (${format.toUpperCase()})`);
    } catch (err: any) {
      toast.error(err?.message || `Could not export ${format.toUpperCase()} packet.`);
    } finally {
      setExportingFmt(null);
    }
  };

  const roundTitle = ROUND_TITLES[roundType] || 'AI Interview';
  const sessionHeading = sessionCompany ? `${sessionCompany} · ${roundTitle}` : roundTitle;

  // ── End-of-Interview Summary Report (Yoodli-inspired) ──
  if (finished && results) {
    const diffPath = results.difficulty_history || [];
    const topicsCovered = results.topics_covered || {};

    const handleExport = async (fmt: 'pdf' | 'md') => {
      if (exportingFmt) return;
      setExportingFmt(fmt);
      try {
        await downloadSessionExport(results.session_id, fmt);
        toast.success(`Exported interview packet (${fmt.toUpperCase()})`);
      } catch (err: any) {
        toast.error(err?.message || `Could not export ${fmt.toUpperCase()}.`);
      } finally {
        setExportingFmt(null);
      }
    };

    return (
      <AppShell pageTitle="Interview Summary">
        <div className="space-y-6">
          <PageHeader
            breadcrumbs={[
              { label: 'Workspace', to: '/dashboard' },
              { label: 'AI Interview', to: '/ai-interview' },
              { label: 'Summary' },
            ]}
            title="Interview Complete"
            description={`${sessionHeading}${sessionRole ? ` · ${sessionRole}` : ''} · ${results.total_questions} evaluated ${results.total_questions === 1 ? 'answer' : 'answers'} · ${formatDuration(results.duration_secs || timer)}`}
            actions={
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={exportingFmt !== null}
                  onClick={() => handleExport('md')}
                >
                  {exportingFmt === 'md' ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <Download className="size-3.5" />
                  )}
                  Download Markdown
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={exportingFmt !== null}
                  onClick={() => handleExport('pdf')}
                >
                  {exportingFmt === 'pdf' ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <FileText className="size-3.5" />
                  )}
                  Export PDF
                </Button>
                <Button asChild variant="outline" size="sm">
                  <Link to="/interview-history">
                    <History className="size-3.5" />
                    History
                  </Link>
                </Button>
                <Button size="sm" onClick={() => navigate('/ai-interview')}>
                  <RefreshCcw className="size-3.5" />
                  New Interview
                </Button>
              </div>
            }
          />

          {loopId && loopState && (
            loopState.status === 'completed' && loopState.hiring_packet ? (
              <Card className="shadow-none border-primary/30">
                <CardHeader className="pb-3">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <CardTitle className="text-base">Hiring Committee Packet</CardTitle>
                      <CardDescription className="text-xs mt-1">
                        Overall {loopState.hiring_packet.overall}/100 · {loopState.rounds.length} rounds completed
                      </CardDescription>
                    </div>
                    <StatusBadge tone={scoreTone(loopState.hiring_packet.overall)}>
                      {loopState.hiring_packet.verdict}
                    </StatusBadge>
                  </div>
                </CardHeader>
                <CardContent className="space-y-4">
                  {loopState.hiring_packet.committee_summary && (
                    <p className="text-sm text-muted-foreground leading-relaxed">
                      {loopState.hiring_packet.committee_summary}
                    </p>
                  )}
                  <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
                    {Object.entries(loopState.hiring_packet.competencies).map(([name, score]) => (
                      <div key={name} className="rounded-lg border border-border p-3">
                        <p className="text-[11px] text-muted-foreground">
                          {name.replaceAll('_', ' ').toUpperCase()}
                        </p>
                        <p className="text-lg font-semibold font-mono tabular-nums mt-1">{score}/100</p>
                      </div>
                    ))}
                  </div>
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                    <div className="rounded-lg border border-border p-3">
                      <p className="text-xs font-medium text-foreground mb-2">Per-round scores</p>
                      <div className="flex flex-wrap gap-2">
                        {loopState.hiring_packet.rounds.map((round) => (
                          <StatusBadge key={`${round.round_index}-${round.round_type}`} tone={scoreTone(round.avg_score)}>
                            R{round.round_index + 1} {round.round_type.replaceAll('_', ' ')} · {round.avg_score}
                          </StatusBadge>
                        ))}
                      </div>
                    </div>
                    <div className="rounded-lg border border-border p-3">
                      <p className="text-xs font-medium text-foreground mb-2">Strengths & gaps</p>
                      <p className="text-xs text-muted-foreground">
                        {loopState.hiring_packet.strengths.slice(0, 2).join(' ') ||
                          'No strong areas identified automatically.'}
                      </p>
                      {loopState.hiring_packet.gaps[0] && (
                        <p className="text-xs text-warning mt-1">{loopState.hiring_packet.gaps[0]}</p>
                      )}
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={exportingFmt !== null}
                      onClick={() => exportLoopPacket('md')}
                    >
                      {exportingFmt === 'md' ? <Loader2 className="size-3.5 animate-spin" /> : <Download className="size-3.5" />}
                      Export Packet MD
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={exportingFmt !== null}
                      onClick={() => exportLoopPacket('pdf')}
                    >
                      {exportingFmt === 'pdf' ? <Loader2 className="size-3.5 animate-spin" /> : <FileText className="size-3.5" />}
                      Export Packet PDF
                    </Button>
                  </div>
                </CardContent>
              </Card>
            ) : (
              <Card className="shadow-none">
                <CardContent className="py-4 flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <p className="text-sm font-medium text-foreground">Round complete</p>
                    <p className="text-xs text-muted-foreground mt-1">
                      Round score: {results.avg_score}/100
                      {loopState.rounds[loopState.current_round_index + 1]
                        ? ` · Next: ${loopState.rounds[loopState.current_round_index + 1].round_type.replaceAll('_', ' ')}`
                        : ''}
                    </p>
                  </div>
                  {loopState.rounds[loopState.current_round_index + 1] && (
                    <Button size="sm" onClick={advanceLoop} disabled={advancingLoop}>
                      {advancingLoop ? <Loader2 className="size-3.5 animate-spin" /> : <ArrowRight className="size-3.5" />}
                      Continue to Next Round
                    </Button>
                  )}
                </CardContent>
              </Card>
            )
          )}

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            <MetricCard
              label="Overall Score"
              value={`${results.avg_score}/100`}
              tone={scoreTone(results.avg_score)}
              hint="Average across evaluated turns"
            />
            <MetricCard
              label="Final Difficulty"
              value={
                results.final_difficulty
                  ? results.final_difficulty.charAt(0).toUpperCase() + results.final_difficulty.slice(1)
                  : currentDifficulty
              }
              hint="Adjusted dynamically by agent"
            />
            <MetricCard
              label="Duration"
              value={formatDuration(results.duration_secs || timer)}
              hint={`${results.total_questions} questions answered`}
            />
          </div>

          {(diffPath.length > 0 || Object.keys(topicsCovered).length > 0) && (
            <Card className="shadow-none">
              <CardHeader className="pb-3">
                <CardTitle className="text-sm font-medium">Adaptive Difficulty Path &amp; Topics</CardTitle>
                <CardDescription className="text-xs">
                  How the agent adjusted difficulty across your session
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                {diffPath.length > 0 && (
                  <div className="flex flex-wrap items-center gap-2">
                    {diffPath.map((d, idx) => (
                      <div key={idx} className="flex items-center gap-2">
                        <StatusBadge tone={diffTone(d)}>
                          Q{idx + 1}: {d}
                        </StatusBadge>
                        {idx < diffPath.length - 1 && (
                          <ArrowRight className="size-3.5 text-muted-foreground" />
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {Object.keys(topicsCovered).length > 0 && (
                  <div className="flex flex-wrap gap-2 pt-2 border-t border-border/60">
                    {Object.entries(topicsCovered).map(([topicName, count]) => (
                      <StatusBadge key={topicName} tone="neutral">
                        {topicName} ({count})
                      </StatusBadge>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          {(results.delivery_summary || (results.covered_competencies && results.covered_competencies.length > 0)) && (
            <Card className="shadow-none">
              <CardHeader className="pb-3">
                <CardTitle className="text-sm font-medium flex items-center gap-2">
                  <Activity className="size-4 text-primary" />
                  Content vs. Delivery Telemetry
                </CardTitle>
                <CardDescription className="text-xs">
                  Comparison between answer substance and spoken / camera delivery metrics across {results.delivery_summary?.sample_count ?? 0} tracked turns
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                {results.delivery_summary && (
                  <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3 text-xs">
                    <div className="rounded-lg border border-border p-3">
                      <p className="text-muted-foreground">Content Score</p>
                      <p className="text-lg font-semibold tabular-nums text-foreground mt-0.5">
                        {results.delivery_summary.content_score}/100
                      </p>
                    </div>
                    <div className="rounded-lg border border-border p-3">
                      <p className="text-muted-foreground">Delivery Score</p>
                      <p className="text-lg font-semibold tabular-nums text-primary mt-0.5">
                        {results.delivery_summary.delivery_score}/100
                      </p>
                    </div>
                    <div className="rounded-lg border border-border p-3">
                      <p className="text-muted-foreground">Avg Cadence</p>
                      <p className="text-lg font-semibold tabular-nums text-foreground mt-0.5">
                        {results.delivery_summary.avg_wpm > 0 ? `${results.delivery_summary.avg_wpm} WPM` : '—'}
                      </p>
                    </div>
                    <div className="rounded-lg border border-border p-3">
                      <p className="text-muted-foreground">Total Fillers</p>
                      <p className="text-lg font-semibold tabular-nums text-foreground mt-0.5">
                        {results.delivery_summary.total_fillers}
                      </p>
                    </div>
                    <div className="rounded-lg border border-border p-3">
                      <p className="text-muted-foreground">Avg Long Pause</p>
                      <p className="text-lg font-semibold tabular-nums text-foreground mt-0.5">
                        {results.delivery_summary.avg_pause_secs}s
                      </p>
                    </div>
                    <div className="rounded-lg border border-border p-3">
                      <p className="text-muted-foreground">Composure</p>
                      <p className="text-lg font-semibold tabular-nums text-foreground mt-0.5">
                        {results.delivery_summary.avg_composure_score !== null
                          ? `${results.delivery_summary.avg_composure_score}%`
                          : 'Off'}
                      </p>
                    </div>
                  </div>
                )}

                {results.covered_competencies && results.covered_competencies.length > 0 && (
                  <div className="pt-2 border-t border-border/60 flex flex-wrap items-center gap-2 text-xs">
                    <span className="text-muted-foreground font-medium">STAR Competencies Practiced:</span>
                    {results.covered_competencies.map((comp) => (
                      <StatusBadge key={comp} tone="success">
                        <CheckCircle2 className="size-3" />
                        {comp}
                      </StatusBadge>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          <section className="space-y-3">
            <h2 className="text-sm font-semibold tracking-tight text-foreground">
              Answer-by-Answer Feedback
            </h2>
            {results.answers.length === 0 ? (
              <Card className="shadow-none">
                <CardContent className="py-8 text-center text-sm text-muted-foreground">
                  This session ended before any answers were submitted.
                </CardContent>
              </Card>
            ) : (
              <div className="space-y-3">
                {results.answers.map((a, idx) => (
                  <Card
                    key={idx}
                    className={cn(
                      'shadow-none',
                      a.score < 75 && 'border-warning/40',
                    )}
                  >
                    <CardHeader className="pb-3">
                      <div className="flex items-start justify-between gap-4">
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                            <span className="font-mono">Q{idx + 1}</span>
                            {a.topic && <StatusBadge tone="neutral">{a.topic}</StatusBadge>}
                            {a.difficulty && <StatusBadge tone={diffTone(a.difficulty)}>{a.difficulty}</StatusBadge>}
                          </div>
                          <CardTitle className="text-sm font-medium leading-snug pt-1">
                            {a.question}
                          </CardTitle>
                        </div>
                        <StatusBadge tone={scoreTone(a.score)} className="font-mono tabular-nums shrink-0">
                          {a.score}/100
                        </StatusBadge>
                      </div>
                    </CardHeader>
                    <CardContent className="space-y-3 text-sm">
                      {a.answer && (
                        <div className="rounded-md bg-muted/50 border border-border px-3 py-2 text-xs text-muted-foreground">
                          <span className="font-medium text-foreground">Your answer: </span>
                          {a.answer}
                        </div>
                      )}
                      <p className="text-muted-foreground leading-relaxed">{a.feedback}</p>
                      {(a.strengths?.length > 0 || a.improvements?.length > 0) && (
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2 border-t border-border/60">
                          {a.strengths?.length > 0 && (
                            <div className="space-y-1">
                              <p className="text-xs font-medium text-success">Strengths</p>
                              <ul className="space-y-1 text-xs text-muted-foreground">
                                {a.strengths.map((s, j) => (
                                  <li key={j} className="flex items-start gap-1.5">
                                    <CheckCircle2 className="size-3.5 text-success shrink-0 mt-0.5" />
                                    <span>{s}</span>
                                  </li>
                                ))}
                              </ul>
                            </div>
                          )}
                          {a.improvements?.length > 0 && (
                            <div className="space-y-1">
                              <p className="text-xs font-medium text-warning">Improvements</p>
                              <ul className="space-y-1 text-xs text-muted-foreground">
                                {a.improvements.map((s, j) => (
                                  <li key={j} className="flex items-start gap-1.5">
                                    <ArrowUpRight className="size-3.5 text-warning shrink-0 mt-0.5" />
                                    <span>{s}</span>
                                  </li>
                                ))}
                              </ul>
                            </div>
                          )}
                        </div>
                      )}
                      <AnswerCoachingActions
                        sessionId={results.session_id}
                        roundType={roundType}
                        question={a.question}
                        userAnswer={a.answer}
                        score={a.score}
                        feedback={a.feedback}
                        topic={a.topic}
                        difficulty={a.difficulty}
                      />
                    </CardContent>
                  </Card>
                ))}
              </div>
            )}
          </section>

          <div className="flex flex-wrap gap-3">
            <Button onClick={() => navigate('/dashboard')}>
              <BarChart2 className="size-4" />
              Back to Dashboard
            </Button>
            <Button variant="outline" onClick={() => navigate('/ai-interview')}>
              <RefreshCcw className="size-4" />
              Start Another Session
            </Button>
          </div>
        </div>
      </AppShell>
    );
  }

  // ── Live Interview Room (Yoodli-inspired) ──
  const totalTimedSecs = sessionDurationMins * 60;
  const remainingSecs =
    sessionMode === 'timed' && deadlineTs !== null
      ? Math.max(0, Math.round(deadlineTs - nowSec))
      : null;
  const progressPct =
    sessionMode === 'timed' && remainingSecs !== null && totalTimedSecs > 0
      ? Math.min(100, Math.round(((totalTimedSecs - remainingSecs) / totalTimedSecs) * 100))
      : Math.min(100, Math.round((qNum / sessionMaxQ) * 100));

  return (
    <AppShell pageTitle={sessionHeading}>
      <div className="flex flex-col gap-4 min-h-[calc(100vh-7.5rem)]">
        {loopId && loopState && (
          <div className="rounded-lg border border-border bg-card px-3 py-2.5">
            <div className="flex flex-wrap items-center gap-2">
              {loopState.rounds.map((round, index) => (
                <div key={`${round.round_index}-${round.round_type}`} className="flex items-center gap-2">
                  {index > 0 && <ArrowRight className="size-3 text-muted-foreground" />}
                  <StatusBadge
                    tone={
                      round.status === 'completed'
                        ? 'success'
                        : round.status === 'active'
                          ? 'accent'
                          : 'neutral'
                    }
                  >
                    Round {index + 1}/{loopState.rounds.length}: {round.round_type.replaceAll('_', ' ').toUpperCase()}
                  </StatusBadge>
                </div>
              ))}
            </div>
          </div>
        )}
        {/* Session Header Bar */}
        <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-border">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <h1 className="text-base sm:text-lg font-semibold tracking-tight text-foreground truncate">
              {sessionHeading}
            </h1>
            {sessionRole && <StatusBadge tone="neutral">{sessionRole}</StatusBadge>}
            <StatusBadge tone="accent" className="font-mono tabular-nums">
              {sessionMode === 'timed' ? `Q${qNum} · ${sessionDurationMins}m Timed` : `Q${qNum}/${sessionMaxQ}`}
            </StatusBadge>
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            <StatusBadge
              tone={wsStatus === 'connected' ? 'success' : wsStatus === 'rest_fallback' ? 'warning' : 'neutral'}
            >
              {wsStatus === 'connected' ? <Wifi className="size-3" /> : <WifiOff className="size-3" />}
              {wsStatus === 'connected'
                ? 'Live WebSocket'
                : wsStatus === 'reconnecting'
                  ? 'Reconnecting…'
                  : wsStatus === 'rest_fallback'
                    ? 'REST Fallback'
                    : 'Connecting…'}
            </StatusBadge>

            {liveAvailable && (
              <div className="inline-flex rounded-lg border border-border bg-muted/40 p-0.5">
                <button
                  type="button"
                  onClick={() => setLiveMode('standard')}
                  className={cn(
                    'rounded-md px-2 py-1 text-xs font-medium transition-colors',
                    liveMode === 'standard'
                      ? 'bg-background text-foreground shadow-xs'
                      : 'text-muted-foreground hover:text-foreground',
                  )}
                >
                  Standard Voice
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setErrorMsg('');
                    setLiveMode('live');
                  }}
                  className={cn(
                    'rounded-md px-2 py-1 text-xs font-medium transition-colors',
                    liveMode === 'live'
                      ? 'bg-primary text-primary-foreground shadow-xs'
                      : 'text-muted-foreground hover:text-foreground',
                  )}
                >
                  Live Audio
                </button>
              </div>
            )}

            {liveMode === 'live' && (
              <>
                <StatusBadge
                  tone={
                    liveStatus === 'listening'
                      ? 'success'
                      : liveStatus === 'fallback'
                        ? 'warning'
                        : liveStatus === 'interrupted'
                          ? 'danger'
                          : 'accent'
                  }
                >
                  {liveStatus === 'speaking'
                    ? 'Interviewer Speaking'
                    : liveStatus === 'interrupted'
                      ? 'Interrupted / Barge-in'
                      : liveStatus === 'muted'
                        ? 'Muted'
                        : liveStatus === 'fallback'
                          ? 'Fallback to Standard'
                          : liveStatus.charAt(0).toUpperCase() + liveStatus.slice(1)}
                </StatusBadge>
                <Button
                  variant={liveVoice.muted ? 'secondary' : 'outline'}
                  size="xs"
                  onClick={liveVoice.toggleMute}
                >
                  {liveVoice.muted ? <Mic className="size-3" /> : <MicOff className="size-3" />}
                  {liveVoice.muted ? 'Unmute' : 'Mute'}
                </Button>
                <Button variant="outline" size="xs" onClick={liveVoice.interrupt}>
                  <Square className="size-3" />
                  Interrupt
                </Button>
              </>
            )}

            <Button
              variant={ttsEnabled ? 'secondary' : 'outline'}
              size="xs"
              onClick={() => {
                if (ttsEnabled) window.speechSynthesis?.cancel();
                setTtsEnabled((v) => !v);
              }}
            >
              {ttsEnabled ? <Volume2 className="size-3.5" /> : <VolumeX className="size-3.5" />}
              {ttsEnabled ? 'Voice On' : 'Voice Off'}
            </Button>

            <div
              className={cn(
                'inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-mono tabular-nums',
                sessionMode === 'timed' && remainingSecs !== null && remainingSecs <= 120
                  ? 'border-destructive/40 bg-destructive-subtle text-destructive'
                  : 'border-border bg-card text-foreground',
              )}
              title={sessionMode === 'timed' ? 'Time remaining' : 'Elapsed time'}
            >
              <Clock className="size-3.5 text-muted-foreground" />
              {sessionMode === 'timed' && remainingSecs !== null
                ? `${formatDuration(remainingSecs)} left`
                : formatDuration(timer)}
            </div>

            {sessionId && (
              <Button variant="destructive" size="xs" onClick={endEarly} disabled={loading}>
                <Square className="size-3" />
                End Session
              </Button>
            )}
          </div>
        </div>

        <Progress value={progressPct} aria-label="Interview question progress" className="h-1.5" />

        <DeliveryTelemetryStrip
          speechSupported={speech.supported}
          listening={speech.listening}
          wpm={speech.wpm}
          fillerCount={speech.fillerCount}
          longPauses={speech.longPauses}
          interimText={speech.currentText}
          speechError={speech.errorMsg}
          onToggleMic={toggleMic}
          camStreaming={facial.streaming}
          camLoading={facial.modelsState === 'loading'}
          faceDetected={facial.faceDetected}
          composureScore={facial.composureScore}
          dominantEmotion={facial.dominant.name}
          camError={facial.errorMsg}
          videoRef={facial.videoRef}
          onToggleCam={() => (facial.streaming ? facial.stopCamera() : facial.startCamera())}
        />

        {liveMode === 'live' && (
          <LiveVoiceStage
            status={liveStatus}
            muted={liveVoice.muted}
            micLevel={liveVoice.micLevel}
            qNum={qNum}
            maxQ={sessionMaxQ}
            sessionMode={sessionMode}
            currentTopic={currentTopic}
            interviewerText={liveInterviewerText}
            candidateText={liveCandidateText}
            onToggleMute={liveVoice.toggleMute}
            onInterrupt={liveVoice.interrupt}
            onSendText={(text) => {
              liveVoice.sendTextAnswer(text);
            }}
            onSwitchStandard={() => setLiveMode('standard')}
            onEndSession={endEarly}
          />
        )}

        {errorMsg && (
          <ErrorState
            title="Session notice"
            message={errorMsg}
            onRetry={!sessionId ? startSession : undefined}
          />
        )}

        {/* Adaptive Interview Workspace (split-screen for DSA & System Design) */}
        <div className="flex-1 grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
          {/* Transcript + Composer */}
          <div
            className={cn(
              'flex flex-col rounded-xl border border-border bg-card overflow-hidden',
              roundType === 'dsa' || roundType === 'system_design' ? 'lg:col-span-6' : 'lg:col-span-8',
            )}
          >
            <div
              ref={chatRef}
              className="flex-1 min-h-[380px] max-h-[58vh] overflow-y-auto p-4 sm:p-5 space-y-4"
            >
              {messages.map((m, i) => {
                if (m.role === 'ai') {
                  return (
                    <div key={i} className="space-y-1.5">
                      <div className="flex items-center gap-2 text-xs text-muted-foreground">
                        <span className="font-medium text-foreground">Interviewer</span>
                        <span>·</span>
                        <span className="font-mono">Q{m.qNum}</span>
                        {m.topic && (
                          <>
                            <span>·</span>
                            <span>{m.topic}</span>
                          </>
                        )}
                        {m.streaming && (
                          <StatusBadge tone="accent" className="py-0">
                            Streaming
                          </StatusBadge>
                        )}
                      </div>
                      <div className="rounded-lg border border-border bg-muted/40 px-4 py-3 text-sm leading-relaxed text-foreground whitespace-pre-wrap">
                        {m.content}
                        {speaking && !m.streaming && i === messages.length - 1 && (
                          <div className="voice-wave mt-2" aria-label="Reading question aloud">
                            <span />
                            <span />
                            <span />
                            <span />
                            <span />
                          </div>
                        )}
                      </div>
                    </div>
                  );
                }

                if (m.role === 'user') {
                  return (
                    <div key={i} className="space-y-1.5 flex flex-col items-end">
                      <span className="text-xs font-medium text-primary">Your Answer</span>
                      <div className="rounded-lg border border-primary/25 bg-primary/5 px-4 py-3 text-sm leading-relaxed text-foreground max-w-[90%] whitespace-pre-wrap">
                        {m.content}
                      </div>
                    </div>
                  );
                }

                if (m.role === 'feedback') {
                  const sc = m.score ?? 0;
                  return (
                    <div
                      key={i}
                      className="rounded-lg border border-border bg-background p-4 space-y-2.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-medium text-muted-foreground">
                          Turn Evaluation
                        </span>
                        <StatusBadge tone={scoreTone(sc)} className="font-mono tabular-nums">
                          {sc}/100
                        </StatusBadge>
                      </div>
                      <p className="text-sm text-foreground/90 leading-relaxed">{m.feedback}</p>
                      {(m.strengths?.length || m.improvements?.length) ? (
                        <div className="flex flex-wrap gap-1.5 pt-1">
                          {m.strengths?.map((s, j) => (
                            <StatusBadge key={`s-${j}`} tone="success">
                              <CheckCircle2 className="size-3" />
                              {s}
                            </StatusBadge>
                          ))}
                          {m.improvements?.map((s, j) => (
                            <StatusBadge key={`i-${j}`} tone="warning">
                              <ArrowUpRight className="size-3" />
                              {s}
                            </StatusBadge>
                          ))}
                        </div>
                      ) : null}
                    </div>
                  );
                }

                if (m.role === 'hint') {
                  return (
                    <div
                      key={i}
                      className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-4 py-3 text-sm text-foreground space-y-1"
                    >
                      <div className="flex items-center gap-1.5 text-xs font-medium text-amber-600 dark:text-amber-400">
                        <Lightbulb className="size-3.5" />
                        <span>Interviewer Hint{m.topic ? ` · ${m.topic}` : ''}</span>
                      </div>
                      <p className="leading-relaxed text-foreground/90">{m.content}</p>
                    </div>
                  );
                }

                return null;
              })}

              {loading && !streamingRef.current && (
                <div className="flex items-center gap-2.5 rounded-lg border border-border bg-muted/30 px-4 py-3 text-xs text-muted-foreground">
                  <Loader2 className="size-3.5 animate-spin text-primary" />
                  <span>{statusText || 'Thinking…'}</span>
                </div>
              )}
            </div>

            {/* Answer Composer */}
            <div className="border-t border-border bg-background/60 p-4 space-y-2.5">
              {speech.errorMsg && (
                <div className="flex items-center gap-2 text-xs text-destructive">
                  <AlertCircle className="size-3.5 shrink-0" />
                  <span>{speech.errorMsg}</span>
                </div>
              )}

              <div className="flex items-center justify-between gap-2 flex-wrap">
                <div className="flex items-center gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    disabled={loading || !sessionId}
                    onClick={() => sendCommand('hint')}
                    title="Get a 1-sentence hint without affecting your score or question count"
                  >
                    <Lightbulb className="size-3.5 text-amber-500" />
                    Request Hint
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    disabled={loading || !sessionId}
                    onClick={() => sendCommand('skip_topic')}
                    title="Switch cleanly to the next topic in your interview plan"
                  >
                    <SkipForward className="size-3.5" />
                    Skip Topic
                  </Button>
                </div>
                <span className="text-[11px] text-muted-foreground">
                  Hints &amp; topic skips keep your question count intact
                </span>
              </div>

              <div className="flex items-end gap-2">
                <Button
                  type="button"
                  variant={speech.listening ? 'destructive' : 'outline'}
                  size="icon"
                  onClick={toggleMic}
                  aria-label={speech.listening ? 'Stop voice recording' : 'Start voice dictation'}
                  title={speech.listening ? 'Stop recording' : 'Voice input'}
                  className="shrink-0"
                >
                  {speech.listening ? <MicOff className="size-4" /> : <Mic className="size-4" />}
                </Button>

                <Textarea
                  id="interview-answer"
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) {
                      e.preventDefault();
                      submitAnswer();
                    }
                  }}
                  placeholder={
                    speech.listening
                      ? 'Listening… speak your answer or click mic to stop'
                      : 'Write your answer (Enter to send, Shift+Enter for new line)…'
                  }
                  rows={3}
                  className="min-h-[72px] resize-none"
                />

                <Button
                  type="button"
                  onClick={() => submitAnswer()}
                  disabled={!input.trim() || loading || !sessionId}
                  className="shrink-0"
                >
                  <Send className="size-4" />
                  <span className="hidden sm:inline">Send</span>
                </Button>
              </div>
            </div>
          </div>

          {roundType === 'dsa' && (
            <div className="lg:col-span-6 rounded-xl border border-border bg-card flex flex-col overflow-hidden min-h-[460px]">
              <div className="px-3.5 py-2.5 border-b border-border flex flex-wrap items-center justify-between gap-2 bg-muted/20">
                <div className="flex items-center gap-2">
                  <Code2 className="size-4 text-primary" />
                  <span className="text-xs font-semibold text-foreground">Live DSA Editor</span>
                </div>
                <div className="flex items-center gap-2">
                  <select
                    aria-label="Code language"
                    value={codeLang}
                    onChange={(e) => {
                      const nextLang = e.target.value as 'python' | 'javascript' | 'typescript';
                      const prevTemplate = CODE_TEMPLATES[codeLang];
                      setCodeLang(nextLang);
                      if (!codeValue.trim() || codeValue === prevTemplate) {
                        setCodeValue(CODE_TEMPLATES[nextLang]);
                      }
                    }}
                    className="h-7 rounded-md border border-border bg-background px-2 text-xs text-foreground"
                  >
                    <option value="python">Python</option>
                    <option value="javascript">JavaScript</option>
                    <option value="typescript">TypeScript</option>
                  </select>
                  <Button
                    type="button"
                    size="sm"
                    className="h-7 px-2.5 text-xs"
                    disabled={loading || !sessionId || !codeValue.trim()}
                    onClick={() =>
                      submitAnswer(
                        input.trim() ||
                          `Here is my ${codeLang} solution. Please review correctness, time/space complexity, and edge cases.`,
                      )
                    }
                  >
                    <Send className="size-3.5" />
                    Send Code Context
                  </Button>
                </div>
              </div>
              <div className="h-[410px] w-full">
                <Suspense
                  fallback={
                    <div className="h-full flex items-center justify-center text-xs text-muted-foreground gap-2">
                      <Loader2 className="size-4 animate-spin" />
                      Loading code editor…
                    </div>
                  }
                >
                  <MonacoEditor
                    height="410px"
                    language={codeLang}
                    theme="vs-dark"
                    value={codeValue}
                    onChange={(val) => setCodeValue(val || '')}
                    options={{
                      minimap: { enabled: false },
                      fontSize: 13,
                      lineNumbersMinChars: 3,
                      scrollBeyondLastLine: false,
                      automaticLayout: true,
                    }}
                  />
                </Suspense>
              </div>
            </div>
          )}

          {roundType === 'system_design' && (
            <div className="lg:col-span-6">
              <SystemDesignWhiteboard
                disabled={loading || !sessionId}
                onChange={setDiagramSnapshot}
                onSendSnapshot={() =>
                  submitAnswer(
                    input.trim() ||
                      'I have updated the system architecture diagram. Please critique scalability, bottlenecks, and trade-offs.',
                  )
                }
              />
            </div>
          )}

          {/* Visible Agent State Panel */}
          <aside
            className={cn(
              'space-y-4',
              roundType === 'dsa' || roundType === 'system_design' ? 'lg:col-span-12' : 'lg:col-span-4',
            )}
          >
            {roundType === 'behavioral' && (
              <Card className="shadow-none">
                <CardHeader className="pb-2">
                  <button
                    type="button"
                    onClick={() => setStoriesOpen((v) => !v)}
                    className="flex items-center justify-between w-full text-left"
                  >
                    <span className="text-sm font-medium flex items-center gap-2">
                      <BookMarked className="size-4 text-primary" />
                      Your STAR Stories ({starStories.length})
                    </span>
                    {storiesOpen ? (
                      <ChevronUp className="size-4 text-muted-foreground" />
                    ) : (
                      <ChevronDown className="size-4 text-muted-foreground" />
                    )}
                  </button>
                </CardHeader>
                {storiesOpen && (
                  <CardContent className="space-y-2 text-xs pt-1">
                    {starStories.length === 0 ? (
                      <div className="rounded-md border border-border bg-muted/30 p-2.5 space-y-1.5">
                        <p className="text-muted-foreground">
                          No STAR stories saved yet. Save reusable Situation–Task–Action–Result notes for quick recall.
                        </p>
                        <Link to="/story-vault" className="text-primary font-medium hover:underline inline-flex items-center gap-1">
                          Open Story Vault <ArrowUpRight className="size-3" />
                        </Link>
                      </div>
                    ) : (
                      <div className="space-y-2 max-h-60 overflow-y-auto pr-1">
                        {starStories.map((story) => {
                          const isOpen = expandedStoryId === story.id;
                          return (
                            <div
                              key={story.id}
                              className="rounded-md border border-border bg-muted/20 p-2.5 space-y-1.5"
                            >
                              <button
                                type="button"
                                className="w-full text-left flex items-start justify-between gap-2"
                                onClick={() => setExpandedStoryId(isOpen ? null : story.id)}
                              >
                                <div>
                                  <StatusBadge tone="accent" className="mb-1">
                                    {story.competency}
                                  </StatusBadge>
                                  <p className="font-medium text-foreground">{story.title}</p>
                                </div>
                                {isOpen ? (
                                  <ChevronUp className="size-3.5 text-muted-foreground shrink-0 mt-1" />
                                ) : (
                                  <ChevronDown className="size-3.5 text-muted-foreground shrink-0 mt-1" />
                                )}
                              </button>
                              {isOpen && (
                                <div className="space-y-1 text-[11px] text-muted-foreground border-t border-border/60 pt-1.5">
                                  {story.situation && <p><strong className="text-foreground">S:</strong> {story.situation}</p>}
                                  {story.task && <p><strong className="text-foreground">T:</strong> {story.task}</p>}
                                  {story.action && <p><strong className="text-foreground">A:</strong> {story.action}</p>}
                                  {story.result && <p><strong className="text-foreground">R:</strong> {story.result}</p>}
                                  {story.impact_metrics && (
                                    <p className="text-success font-medium">Impact: {story.impact_metrics}</p>
                                  )}
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </CardContent>
                )}
              </Card>
            )}
            <Card className="shadow-none">
              <CardHeader className="pb-3">
                <CardTitle className="text-sm font-medium flex items-center gap-2">
                  <Cpu className="size-4 text-primary" />
                  Agent State
                </CardTitle>
                <CardDescription className="text-xs">
                  Live LangGraph interviewer telemetry
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-3 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-muted-foreground">Current Topic</span>
                  <span className="font-medium text-foreground text-right truncate max-w-[170px]">
                    {currentTopic || 'General'}
                  </span>
                </div>

                <div className="flex items-center justify-between gap-2">
                  <span className="text-muted-foreground">Difficulty</span>
                  <StatusBadge tone={diffTone(currentDifficulty)}>{currentDifficulty}</StatusBadge>
                </div>

                <div className="flex items-center justify-between gap-2">
                  <span className="text-muted-foreground">Last Transition</span>
                  <span className="font-mono text-foreground">{lastAction}</span>
                </div>

                <Separator />

                <div className="space-y-1">
                  <span className="text-muted-foreground">Agent Decision Note</span>
                  <p className="text-foreground/90 leading-relaxed rounded-md bg-muted/50 border border-border px-2.5 py-2">
                    {agentNote || 'Awaiting candidate response.'}
                  </p>
                </div>

                <div className="grid grid-cols-2 gap-2 pt-1">
                  <div className="rounded-md border border-border px-2.5 py-2">
                    <p className="text-[11px] text-muted-foreground">Strong Streak</p>
                    <p className="text-base font-semibold font-mono tabular-nums text-success">
                      {streak.good}
                    </p>
                  </div>
                  <div className="rounded-md border border-border px-2.5 py-2">
                    <p className="text-[11px] text-muted-foreground">Support Needed</p>
                    <p className="text-base font-semibold font-mono tabular-nums text-warning">
                      {streak.weak}
                    </p>
                  </div>
                </div>

                <Separator />

                <div className="flex items-center justify-between gap-2">
                  <span className="text-muted-foreground">Experience Level</span>
                  <StatusBadge tone="neutral">
                    {EXPERIENCE_LABELS[experienceLevel] || experienceLevel}
                  </StatusBadge>
                </div>

                <div className="flex items-center justify-between gap-2">
                  <span className="text-muted-foreground inline-flex items-center gap-1.5">
                    <FileText className="size-3.5" />
                    Resume Context
                  </span>
                  <StatusBadge
                    tone={
                      resumeSource === 'resume'
                        ? 'success'
                        : resumeSource === 'custom_skills'
                          ? 'accent'
                          : 'neutral'
                    }
                  >
                    {resumeSource === 'resume'
                      ? 'Attached'
                      : resumeSource === 'custom_skills'
                        ? 'Quick Profile'
                        : hasResume
                          ? 'Attached'
                          : 'Standard'}
                  </StatusBadge>
                </div>

                {hasJobDescription && (
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-muted-foreground inline-flex items-center gap-1.5">
                      <Briefcase className="size-3.5" />
                      Target JD
                    </span>
                    <StatusBadge tone="accent">Attached</StatusBadge>
                  </div>
                )}

                {memoryWeakTopics.length > 0 && (
                  <div className="rounded-md border border-amber-500/30 bg-amber-500/5 px-2.5 py-2 space-y-1">
                    <span className="text-[11px] font-medium text-amber-600 dark:text-amber-400">
                      Memory Focus
                    </span>
                    <p className="text-[11px] text-foreground/85 leading-snug">
                      Focusing on prior weak topics: {memoryWeakTopics.slice(0, 3).join(', ')}
                    </p>
                  </div>
                )}

                {wsStatus === 'rest_fallback' && sessionId && !forceRest && (
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    className="w-full"
                    onClick={() => {
                      reconnectAttemptsRef.current = 0;
                      connectWebSocket(sessionId);
                    }}
                  >
                    <RefreshCcw className="size-3" />
                    Reconnect WebSocket
                  </Button>
                )}
              </CardContent>
            </Card>
          </aside>
        </div>
      </div>
    </AppShell>
  );
}

export default function AIInterviewRoom() {
  const { roundType = 'technical' } = useParams();
  const [searchParams] = useSearchParams();
  const loopId = searchParams.get('loopId') || '';
  const urlSessionId = searchParams.get('sessionId') || '';
  const instanceSeqRef = useRef(0);
  const prevRef = useRef({ roundType, loopId, urlSessionId });

  if (
    prevRef.current.roundType !== roundType ||
    prevRef.current.loopId !== loopId ||
    (prevRef.current.urlSessionId !== '' && prevRef.current.urlSessionId !== urlSessionId) ||
    (loopId !== '' && prevRef.current.urlSessionId !== urlSessionId)
  ) {
    instanceSeqRef.current += 1;
  }
  prevRef.current = { roundType, loopId, urlSessionId };

  return <AIInterviewRoomContent key={instanceSeqRef.current} />;
}
