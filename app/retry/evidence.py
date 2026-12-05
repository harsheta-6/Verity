from app.ledger import LedgerError


class RecordingExecutor:
    def __init__(self, executor, ledger):
        self.executor, self.ledger = executor, ledger

    def execute(self, sql, dataset, run_id, *, role):
        if role not in ("rederived", "statistical"):
            raise LedgerError("Verifier recording only accepts verification query roles")
        query = self.executor.execute(sql, dataset, run_id, role=role)
        self.ledger.save_verification_query(query)
        return query
