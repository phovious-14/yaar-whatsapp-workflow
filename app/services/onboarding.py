from app.services.workflow_orchestrator import WorkflowOrchestrator, WorkflowResult


OnboardingResult = WorkflowResult


class WhatsAppOnboardingService(WorkflowOrchestrator):
    # Backward-compatible name while imports migrate to WorkflowOrchestrator.
    pass
