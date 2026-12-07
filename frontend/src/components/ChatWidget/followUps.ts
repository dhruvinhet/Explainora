const makeVideo = 'Help me make a video'
const comparePlans = 'Which plan should I choose?'
const currentPlan = 'What is my plan?'
const signIn = 'How do I sign in?'
const signUp = 'How do I sign up?'
const verifyEmail = 'How do I verify my email?'
const resetPassword = 'How do I reset my password?'
const support = 'How do I contact support?'
const upload = 'Can I add a PDF?'
const videoLength = 'How long can my video be?'
const library = 'Where are my finished videos?'
const upgrade = 'How do I update my plan?'
const refund = 'Where is the refund policy?'
const cancelPlan = 'How do I cancel my subscription?'

const fallbackQuestions = [makeVideo, comparePlans, support]

const questionsByTopic: Partial<Record<string, readonly string[]>> = {
  video_draft: [upload, videoLength],
  reset_password: [signIn, support],
  confirmation: [signIn, resetPassword, support],
  refund: [support, cancelPlan],
  cancel_plan: [currentPlan, refund],
  change_plan: [currentPlan, comparePlans, cancelPlan],
  current_plan: [comparePlans, upgrade, makeVideo],
  billing: [refund, currentPlan, support],
  sign_up: [verifyEmail, signIn, makeVideo],
  sign_in: [resetPassword, verifyEmail, signUp],
  plans: [currentPlan, upgrade, makeVideo],
  library: [makeVideo, upload, currentPlan],
  video_problem: [videoLength, library, support],
  uploads: [makeVideo, videoLength, library],
  create_video: [makeVideo, upload, library],
  account: [currentPlan, resetPassword, library],
  overview: [makeVideo, signUp, comparePlans],
  support: [resetPassword, currentPlan, 'What if my video gets stuck?'],
}

function normalize(question: string) {
  return question.trim().toLowerCase().replace(/[.!?]+$/, '')
}

export function suggestedFollowUps(topic: string | null, lastQuestion: string) {
  const contextual = topic ? questionsByTopic[topic] : undefined
  const current = normalize(lastQuestion)
  return [...new Set([...(contextual ?? []), ...fallbackQuestions])]
    .filter((question) => normalize(question) !== current)
    .slice(0, contextual?.length ?? 3)
}
