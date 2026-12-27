// What ONLYOFFICE offers and the server cannot write into a received file (../../received: save.py,
// pptx_rules.py, pptx_save.py). It would refuse the whole save, and every one after it until the owner
// had undone the change, so the command says so instead of being done.
const UNWRITTEN = {
  docx: ['asc_AddFootnote', 'asc_AddEndnote', 'asc_ConvertFootnoteType', 'asc_RemoveAllFootnotes', 'asc_SetFootnoteProps', 'asc_SetEndnoteProps',
    'add_SectionBreak', 'asc_SetSectionProps', 'asc_SetColumnsProps', 'change_DocSize', 'change_PageOrient', 'put_Margins',
    'asc_SetLineNumbersProps', 'asc_setAutoHyphenation', 'asc_setAutoHyphenationSettings', 'asc_SetWatermarkProps', 'asc_WatermarkRemove',
    'HeadersAndFooters_DifferentFirstPage', 'HeadersAndFooters_DifferentOddandEvenPage', 'HeadersAndFooters_LinkToPrevious',
    'put_PageNum', 'asc_AddPageCount', 'asc_AddTableOfContents', 'asc_AddTableOfFigures', 'asc_AddObjectCaption', 'asc_AddComplexFieldWithInstruction',
    'asc_AddCrossRefToBookmark', 'asc_AddCrossRefToCaption', 'asc_AddCrossRefToNote', 'asc_AddCrossRefToParagraph', 'asc_AddTableFormula',
    'asc_AddContentControl', 'asc_AddContentControlCheckBox', 'asc_AddContentControlDatePicker', 'asc_AddContentControlList', 'asc_AddContentControlPicture',
    'asc_AddMath', 'asc_AddMath2', 'AddTextArt', 'StartAddShape', 'AddShapeOnCurrentPage', 'asc_createSmartArt', 'asc_addOleObject',
    'asc_ChangeColorSchemeByIdx', 'asc_setDocumentProtection', 'addColumnLeft', 'addColumnRight', 'remColumn', 'SplitCell', 'MergeCells'],
  pptx: ['asc_addComment', 'asc_changeComment', 'asc_removeComment', 'asc_RemoveAllComments', 'asc_ResolveAllComments',
    'asc_AddMath', 'asc_AddMath2', 'asc_createSmartArt', 'asc_addOleObject', 'asc_AddVideoUrl', 'asc_AddAudioUrl', 'asc_AddVideo', 'asc_AddAudio',
    'asc_AddAnimation', 'asc_SetAnimationProperties', 'asc_RemoveSelectedAnimEffects', 'asc_SetSelectedAnimEffectsStartType',
    'asc_moveAnimationEarlier', 'asc_moveAnimationLater', 'ApplySlideTransition', 'SlideTransitionApplyToAll', 'asc_HideSlides', 'SetSlideProps',
    'changeSlideSize', 'ChangeLayout', 'ChangeTheme', 'asc_ChangeColorSchemeByIdx', 'asc_changePresentationViewMode', 'asc_setHeaderFooterProperties'],
};
const ELSEWHERE = { docx: ['Word', 'Word에서'], pptx: ['PowerPoint', 'PowerPoint에서'] };
const SHOWN_MS = 5000;

/** Tell the owner *text* over the editor for a while. */
export function say(text) {
  document.querySelector('.said')?.remove();
  const said = document.body.appendChild(document.createElement('div'));
  said.className = 'said';
  said.setAttribute('role', 'status');
  said.textContent = text;
  setTimeout(() => said.remove(), SHOWN_MS);
}

/** Have the commands of *api* that cannot be saved say so. */
export function limit(api, format, korean) {
  const [name, there] = ELSEWHERE[format];
  for (const command of UNWRITTEN[format]) {
    if (typeof api[command] === 'function') {
      api[command] = () => say(korean ? `이 변경은 여기서 저장할 수 없습니다. ${there} 해 주세요.` : `This change cannot be saved here. Make it in ${name}.`);
    }
  }
}
