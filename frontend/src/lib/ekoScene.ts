/** Opening Eko with one scene of a video as the conversation's context. */
export interface EkoSceneContext {
  videoId: string
  sceneIndex: number
  sceneTitle: string
}

export const EKO_SCENE_EVENT = 'eko:ask-scene'

export function askEkoAboutScene(context: EkoSceneContext) {
  window.dispatchEvent(new CustomEvent<EkoSceneContext>(EKO_SCENE_EVENT, { detail: context }))
}
