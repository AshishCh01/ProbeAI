import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { History, FileText, ArrowRight, CheckCircle2, ArrowUpRight, Loader2, Download } from 'lucide-react';
import { toast } from 'sonner';
import { authFetch } from '@/services/api';
import { AppShell } from '@/components/layout/AppShell';
import {
  PageHeader,
  EmptyState,
  ErrorState,
  TableSkeleton,
  StatusBadge,
} from '@/components/shared';
import { AnswerCoachingActions } from '@/components/shared/AnswerCoachingActions';
import { downloadSessionExport } from '@/lib/interviewCoaching';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/button';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';

interface AIHistoryItem {
  id: string;
  round_type: string;
  status: string;
  target_company?: string | null;
  target_role?: string | null;
  difficulty?: string | null;
  current_topic?: string | null;
  total_questions: number;
  avg_score?: number | null;
  duration_secs?: number | null;
  created_at?: string | null;
}

interface PracticeHistoryItem {
  id: string;
  category: string;
  difficulty: string;
  total_score?: number | null;
  num_questions: number;
  created_at?: string | null;
}

interface LoopHistoryItem {
  id: string;
  target_company?: string | null;
  target_role?: string | null;
  experience_level: string;
  use_resume?: boolean;
  resume_id?: string | null;
  current_round_index?: number;
  rounds: Array<{
    round_index: number;
    round_type: string;
    max_questions?: number;
    session_id?: string | null;
    status: 'pending' | 'active' | 'completed';
    avg_score?: number | null;
  }>;
  status: 'active' | 'completed';
  hiring_packet?: {
    overall: number;
    verdict: string;
  } | null;
  created_at?: string | null;
}

interface ReportDetail {
  session_id: string;
  avg_score: number;
  duration_secs: number;
  difficulty_history: string[];
  final_difficulty?: string;
  answers: Array<{
    question: string;
    answer: string;
    score: number;
    feedback: string;
    strengths: string[];
    improvements: string[];
    topic?: string | null;
    difficulty?: string | null;
  }>;
}

function formatDate(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
}

function formatDuration(secs?: number | null): string {
  if (!secs && secs !== 0) return '—';
  const m = Math.floor(secs / 60);
  const s = secs % 60;
  return `${m}m ${String(s).padStart(2, '0')}s`;
}

function scoreTone(score: number): 'success' | 'warning' | 'danger' {
  if (score >= 70) return 'success';
  if (score >= 45) return 'warning';
  return 'danger';
}

export default function InterviewHistory() {
  const [aiHistory, setAiHistory] = useState<AIHistoryItem[]>([]);
  const [practiceHistory, setPracticeHistory] = useState<PracticeHistoryItem[]>([]);
  const [loopHistory, setLoopHistory] = useState<LoopHistoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [reportOpen, setReportOpen] = useState(false);
  const [reportLoading, setReportLoading] = useState(false);
  const [selectedSession, setSelectedSession] = useState<AIHistoryItem | null>(null);
  const [reportDetail, setReportDetail] = useState<ReportDetail | null>(null);
  const [exportingFmt, setExportingFmt] = useState<'pdf' | 'md' | null>(null);

  const loadHistory = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [aiRes, prRes, loopRes] = await Promise.all([
        authFetch('/ai-interview/history'),
        authFetch('/interview/sessions'),
        authFetch('/ai-interview/loops'),
      ]);
      if (!aiRes.ok && !prRes.ok && !loopRes.ok) {
        throw new Error('Failed to load interview history.');
      }
      const [aiData, prData, loopData] = await Promise.all([
        aiRes.ok ? aiRes.json() : [],
        prRes.ok ? prRes.json() : [],
        loopRes.ok ? loopRes.json() : { loops: [] },
      ]);
      setAiHistory(Array.isArray(aiData) ? aiData : []);
      setPracticeHistory(Array.isArray(prData) ? prData : []);
      setLoopHistory(Array.isArray(loopData?.loops) ? loopData.loops : []);
    } catch (err: any) {
      setError(err?.message || 'Unable to load interview history.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadHistory();
  }, [loadHistory]);

  const openReport = async (item: AIHistoryItem) => {
    setSelectedSession(item);
    setReportDetail(null);
    setReportOpen(true);
    setReportLoading(true);
    try {
      const res = await authFetch('/ai-interview/end', {
        method: 'POST',
        body: JSON.stringify({ session_id: item.id }),
      });
      if (res.ok) {
        setReportDetail(await res.json());
      }
    } finally {
      setReportLoading(false);
    }
  };

  return (
    <AppShell pageTitle="Interview History">
      <div className="space-y-6">
        <PageHeader
          breadcrumbs={[
            { label: 'Workspace', to: '/dashboard' },
            { label: 'AI Interview', to: '/ai-interview' },
            { label: 'History' },
          ]}
          title="Interview History"
          description="Review past adaptive AI interviews and completed question-bank sessions."
          actions={
            <Button asChild size="sm">
              <Link to="/ai-interview">
                New Interview
                <ArrowRight className="size-3.5" />
              </Link>
            </Button>
          }
        />

        {error && <ErrorState message={error} onRetry={loadHistory} />}

        {loading ? (
          <TableSkeleton rows={5} />
        ) : (
          <Tabs defaultValue="ai">
            <TabsList>
              <TabsTrigger value="ai">Adaptive AI ({aiHistory.length})</TabsTrigger>
              <TabsTrigger value="loops">Onsite Loops ({loopHistory.length})</TabsTrigger>
              <TabsTrigger value="practice">Practice Bank ({practiceHistory.length})</TabsTrigger>
            </TabsList>

            <TabsContent value="ai" className="pt-4">
              {aiHistory.length === 0 ? (
                <EmptyState
                  icon={History}
                  title="No adaptive interviews yet"
                  description="Start an HR, technical, or company-calibrated AI interview to record your transcript and score trajectory."
                  action={
                    <Button asChild size="sm">
                      <Link to="/ai-interview">Start AI Interview</Link>
                    </Button>
                  }
                />
              ) : (
                <div className="rounded-lg border border-border bg-card overflow-hidden">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Round</TableHead>
                        <TableHead>Company / Role</TableHead>
                        <TableHead>Status</TableHead>
                        <TableHead>Difficulty</TableHead>
                        <TableHead>Duration</TableHead>
                        <TableHead>Date</TableHead>
                        <TableHead>Score</TableHead>
                        <TableHead className="text-right">Report</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {aiHistory.map((item) => (
                        <TableRow key={item.id}>
                          <TableCell className="font-medium capitalize">
                            {item.round_type === 'hr' ? 'HR' : item.round_type}
                            <div className="text-[11px] text-muted-foreground">
                              {item.total_questions} questions
                            </div>
                          </TableCell>
                          <TableCell className="text-xs text-muted-foreground">
                            {item.target_company || 'General'}
                            {item.target_role ? ` · ${item.target_role}` : ''}
                          </TableCell>
                          <TableCell>
                            <StatusBadge tone={item.status === 'completed' ? 'success' : 'warning'}>
                              {item.status}
                            </StatusBadge>
                          </TableCell>
                          <TableCell className="text-xs capitalize text-muted-foreground">
                            {item.difficulty || '—'}
                          </TableCell>
                          <TableCell className="text-xs font-mono tabular-nums text-muted-foreground">
                            {formatDuration(item.duration_secs)}
                          </TableCell>
                          <TableCell className="text-xs text-muted-foreground">
                            {formatDate(item.created_at)}
                          </TableCell>
                          <TableCell>
                            {typeof item.avg_score === 'number' ? (
                              <StatusBadge tone={scoreTone(item.avg_score)} className="font-mono tabular-nums">
                                {item.avg_score}%
                              </StatusBadge>
                            ) : (
                              <span className="text-xs text-muted-foreground">—</span>
                            )}
                          </TableCell>
                          <TableCell className="text-right">
                            {item.status === 'completed' ? (
                              <Button variant="ghost" size="xs" onClick={() => openReport(item)}>
                                <FileText className="size-3.5" />
                                View
                              </Button>
                            ) : (() => {
                              const params = new URLSearchParams({
                                sessionId: item.id,
                              });
                              if (item.target_company) params.set('company', item.target_company);
                              if (item.target_role) params.set('role', item.target_role);
                              return (
                                <Button asChild variant="outline" size="xs">
                                  <Link to={`/ai-interview/${item.round_type}?${params.toString()}`}>
                                    Resume
                                    <ArrowRight className="size-3.5" />
                                  </Link>
                                </Button>
                              );
                            })()}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}
            </TabsContent>

            <TabsContent value="loops" className="pt-4">
              {loopHistory.length === 0 ? (
                <EmptyState
                  icon={History}
                  title="No onsite loops yet"
                  description="Start a multi-round SWE or campus loop to build a Hiring Committee Packet."
                  action={
                    <Button asChild size="sm">
                      <Link to="/ai-interview">Start Onsite Loop</Link>
                    </Button>
                  }
                />
              ) : (
                <div className="rounded-lg border border-border bg-card overflow-hidden">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Loop</TableHead>
                        <TableHead>Company / Role</TableHead>
                        <TableHead>Status</TableHead>
                        <TableHead>Round Scores</TableHead>
                        <TableHead>Verdict</TableHead>
                        <TableHead>Date</TableHead>
                        <TableHead className="text-right">Packet</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {loopHistory.map((loop) => (
                        <TableRow key={loop.id}>
                          <TableCell className="font-medium">
                            {loop.rounds.length}-Round Onsite
                            <div className="text-[11px] text-muted-foreground">
                              {loop.rounds.map((round) => round.round_type.replace('_', ' ')).join(' · ')}
                            </div>
                          </TableCell>
                          <TableCell className="text-xs text-muted-foreground">
                            {loop.target_company || 'General'}
                            {loop.target_role ? ` · ${loop.target_role}` : ''}
                          </TableCell>
                          <TableCell>
                            <StatusBadge tone={loop.status === 'completed' ? 'success' : 'warning'}>
                              {loop.status}
                            </StatusBadge>
                          </TableCell>
                          <TableCell>
                            <div className="flex flex-wrap gap-1">
                              {loop.rounds.map((round) => (
                                <StatusBadge
                                  key={`${loop.id}-${round.round_index}`}
                                  tone={
                                    typeof round.avg_score === 'number'
                                      ? scoreTone(round.avg_score)
                                      : 'neutral'
                                  }
                                >
                                  R{round.round_index + 1}: {typeof round.avg_score === 'number' ? `${round.avg_score}%` : '—'}
                                </StatusBadge>
                              ))}
                            </div>
                          </TableCell>
                          <TableCell>
                            {loop.hiring_packet ? (
                              <StatusBadge tone={scoreTone(loop.hiring_packet.overall)}>
                                {loop.hiring_packet.verdict}
                              </StatusBadge>
                            ) : (
                              <span className="text-xs text-muted-foreground">Pending</span>
                            )}
                          </TableCell>
                          <TableCell className="text-xs text-muted-foreground">
                            {formatDate(loop.created_at)}
                          </TableCell>
                          <TableCell className="text-right">
                            {loop.status === 'completed' ? (
                              <div className="flex justify-end gap-1">
                                <Button
                                  variant="ghost"
                                  size="xs"
                                  onClick={async () => {
                                    try {
                                      const res = await authFetch(`/ai-interview/loops/${encodeURIComponent(loop.id)}/export?format=md`);
                                      if (!res.ok) throw new Error('Markdown export failed');
                                      const blob = await res.blob();
                                      const url = URL.createObjectURL(blob);
                                      const anchor = document.createElement('a');
                                      anchor.href = url;
                                      anchor.download = `probeai-hiring-loop-${loop.id.slice(-6)}.md`;
                                      document.body.appendChild(anchor);
                                      anchor.click();
                                      anchor.remove();
                                      URL.revokeObjectURL(url);
                                      toast.success('Exported Markdown hiring packet');
                                    } catch (err: any) {
                                      toast.error(err?.message || 'Markdown export failed.');
                                    }
                                  }}
                                >
                                  <Download className="size-3.5" />
                                  MD
                                </Button>
                                <Button
                                  variant="ghost"
                                  size="xs"
                                  onClick={async () => {
                                    try {
                                      const res = await authFetch(`/ai-interview/loops/${encodeURIComponent(loop.id)}/export?format=pdf`);
                                      if (!res.ok) throw new Error('PDF export failed');
                                      const blob = await res.blob();
                                      const url = URL.createObjectURL(blob);
                                      const anchor = document.createElement('a');
                                      anchor.href = url;
                                      anchor.download = `probeai-hiring-loop-${loop.id.slice(-6)}.pdf`;
                                      document.body.appendChild(anchor);
                                      anchor.click();
                                      anchor.remove();
                                      URL.revokeObjectURL(url);
                                      toast.success('Exported PDF hiring packet');
                                    } catch (err: any) {
                                      toast.error(err?.message || 'PDF export failed.');
                                    }
                                  }}
                                >
                                  <FileText className="size-3.5" />
                                  PDF
                                </Button>
                              </div>
                            ) : (() => {
                              const activeRound =
                                loop.rounds.find((r) => r.status === 'active' && r.session_id) ||
                                (typeof loop.current_round_index === 'number'
                                  ? loop.rounds[loop.current_round_index]
                                  : undefined);
                              if (!activeRound?.session_id) {
                                return <span className="text-xs text-muted-foreground">In progress</span>;
                              }
                              const params = new URLSearchParams({
                                loopId: loop.id,
                                sessionId: activeRound.session_id,
                                mode: 'questions',
                                questions: String(activeRound.max_questions || 5),
                                experience_level: loop.experience_level || 'fresher',
                              });
                              if (loop.target_company) params.set('company', loop.target_company);
                              if (loop.target_role) params.set('role', loop.target_role);
                              if (loop.resume_id) params.set('resume_id', loop.resume_id);
                              if (loop.use_resume !== undefined) params.set('use_resume', String(loop.use_resume));
                              return (
                                <Button asChild variant="outline" size="xs">
                                  <Link to={`/ai-interview/${activeRound.round_type}?${params.toString()}`}>
                                    Resume
                                    <ArrowRight className="size-3.5" />
                                  </Link>
                                </Button>
                              );
                            })()}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}
            </TabsContent>

            <TabsContent value="practice" className="pt-4">
              {practiceHistory.length === 0 ? (
                <EmptyState
                  icon={History}
                  title="No practice sessions yet"
                  description="Complete a timed question-bank set to see your category scores here."
                  action={
                    <Button asChild size="sm">
                      <Link to="/practice-interview">Open Practice Bank</Link>
                    </Button>
                  }
                />
              ) : (
                <div className="rounded-lg border border-border bg-card overflow-hidden">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Category</TableHead>
                        <TableHead>Difficulty</TableHead>
                        <TableHead>Questions</TableHead>
                        <TableHead>Date</TableHead>
                        <TableHead className="text-right">Score</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {practiceHistory.map((item) => (
                        <TableRow key={item.id}>
                          <TableCell className="font-medium capitalize">
                            {item.category.replace('_', ' ')}
                          </TableCell>
                          <TableCell className="text-xs capitalize text-muted-foreground">
                            {item.difficulty}
                          </TableCell>
                          <TableCell className="text-xs font-mono tabular-nums text-muted-foreground">
                            {item.num_questions}
                          </TableCell>
                          <TableCell className="text-xs text-muted-foreground">
                            {formatDate(item.created_at)}
                          </TableCell>
                          <TableCell className="text-right">
                            {typeof item.total_score === 'number' ? (
                              <StatusBadge tone={scoreTone(item.total_score)} className="font-mono tabular-nums">
                                {item.total_score}%
                              </StatusBadge>
                            ) : (
                              <span className="text-xs text-muted-foreground">—</span>
                            )}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}
            </TabsContent>
          </Tabs>
        )}

        {/* Session Report Dialog */}
        <Dialog open={reportOpen} onOpenChange={setReportOpen}>
          <DialogContent className="sm:max-w-2xl max-h-[85vh] overflow-y-auto">
            <DialogHeader>
              <div className="flex flex-wrap items-start justify-between gap-3 pr-6">
                <div>
                  <DialogTitle className="capitalize">
                    {selectedSession?.target_company ? `${selectedSession.target_company} · ` : ''}
                    {selectedSession?.round_type?.replace('_', ' ')} Interview Report
                  </DialogTitle>
                  <DialogDescription>
                    {selectedSession?.created_at ? formatDate(selectedSession.created_at) : ''} · Score{' '}
                    {reportDetail?.avg_score ?? selectedSession?.avg_score ?? '—'}/100
                  </DialogDescription>
                </div>
                {selectedSession && (
                  <div className="flex items-center gap-2 shrink-0">
                    <Button
                      variant="outline"
                      size="xs"
                      disabled={exportingFmt !== null}
                      onClick={async () => {
                        setExportingFmt('md');
                        try {
                          await downloadSessionExport(selectedSession.id, 'md');
                          toast.success('Exported Markdown packet');
                        } catch (err: any) {
                          toast.error(err?.message || 'Markdown export failed.');
                        } finally {
                          setExportingFmt(null);
                        }
                      }}
                    >
                      {exportingFmt === 'md' ? (
                        <Loader2 className="size-3 animate-spin" />
                      ) : (
                        <Download className="size-3" />
                      )}
                      Markdown
                    </Button>
                    <Button
                      variant="outline"
                      size="xs"
                      disabled={exportingFmt !== null}
                      onClick={async () => {
                        setExportingFmt('pdf');
                        try {
                          await downloadSessionExport(selectedSession.id, 'pdf');
                          toast.success('Exported PDF packet');
                        } catch (err: any) {
                          toast.error(err?.message || 'PDF export failed.');
                        } finally {
                          setExportingFmt(null);
                        }
                      }}
                    >
                      {exportingFmt === 'pdf' ? (
                        <Loader2 className="size-3 animate-spin" />
                      ) : (
                        <FileText className="size-3" />
                      )}
                      Export PDF
                    </Button>
                  </div>
                )}
              </div>
            </DialogHeader>

            {reportLoading ? (
              <div className="py-10 flex items-center justify-center gap-2 text-xs text-muted-foreground">
                <Loader2 className="size-4 animate-spin" />
                Loading detailed report…
              </div>
            ) : !reportDetail ? (
              <p className="text-sm text-muted-foreground py-4">
                Detailed answer breakdown could not be loaded.
              </p>
            ) : (
              <div className="space-y-4">
                {reportDetail.difficulty_history?.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-xs text-muted-foreground mr-1">Difficulty path:</span>
                    {reportDetail.difficulty_history.map((d, i) => (
                      <StatusBadge key={i} tone="neutral">
                        Q{i + 1}: {d}
                      </StatusBadge>
                    ))}
                  </div>
                )}

                <div className="space-y-3">
                  {reportDetail.answers.map((ans, idx) => (
                    <div
                      key={idx}
                      className={cn(
                        'rounded-lg border p-3.5 space-y-2 text-xs',
                        ans.score < 75 ? 'border-warning/40' : 'border-border',
                      )}
                    >
                      <div className="flex items-start justify-between gap-3">
                        <p className="font-medium text-foreground text-sm">
                          Q{idx + 1}: {ans.question}
                        </p>
                        <StatusBadge tone={scoreTone(ans.score)} className="font-mono tabular-nums shrink-0">
                          {ans.score}/100
                        </StatusBadge>
                      </div>
                      <p className="text-muted-foreground leading-relaxed">{ans.feedback}</p>
                      {(ans.strengths?.length > 0 || ans.improvements?.length > 0) && (
                        <div className="flex flex-wrap gap-1.5 pt-1">
                          {ans.strengths?.map((s, j) => (
                            <StatusBadge key={`s-${j}`} tone="success">
                              <CheckCircle2 className="size-3" />
                              {s}
                            </StatusBadge>
                          ))}
                          {ans.improvements?.map((s, j) => (
                            <StatusBadge key={`i-${j}`} tone="warning">
                              <ArrowUpRight className="size-3" />
                              {s}
                            </StatusBadge>
                          ))}
                        </div>
                      )}
                      <AnswerCoachingActions
                        sessionId={reportDetail.session_id}
                        roundType={selectedSession?.round_type}
                        question={ans.question}
                        userAnswer={ans.answer}
                        score={ans.score}
                        feedback={ans.feedback}
                        topic={ans.topic}
                        difficulty={ans.difficulty}
                      />
                    </div>
                  ))}
                </div>
              </div>
            )}
          </DialogContent>
        </Dialog>
      </div>
    </AppShell>
  );
}
