from typing import Optional

from .connect import resolve_api_key, resolve_api_url
from .errors import AuthenticationError
from .http import HTTPClient
from .services.apps import AppsService
from .services.boltzgen import BoltzGenService
from .services.evolla import EvollaService
from .services.fold import FoldService
from .services.jobs import JobsService
from .services.library import LibraryService
from .services.openmm import OpenMMService
from .services.openmmdl import OpenMMDLService
from .services.reports import ReportsService
from .services.workflows import WorkflowsService


class Client:
    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None, timeout: float = 30.0):
        # An explicit key wins, then FASTFOLD_API_KEY, then the key saved by `fastfold-cli login`.
        resolved_api_key = resolve_api_key(api_key)
        if not resolved_api_key:
            raise AuthenticationError(
                "No Fastfold API key found. Run `fastfold-cli login`, set FASTFOLD_API_KEY, "
                "or pass api_key to Client(api_key=...)."
            )

        resolved_base_url = resolve_api_url(base_url)
        self._http = HTTPClient(base_url=resolved_base_url, api_key=resolved_api_key, timeout=timeout)

        # Services
        self.apps = AppsService(self._http)
        self.fold = FoldService(self._http)
        self.jobs = JobsService(self._http)
        self.workflows = WorkflowsService(self._http)
        self.library = LibraryService(self._http)
        self.openmm = OpenMMService(self.jobs, self.workflows, self.library)
        self.openmmdl = OpenMMDLService(self.workflows, self.library)
        self.evolla = EvollaService(self.jobs, self.workflows, self.library)
        self.boltzgen = BoltzGenService(self.workflows, self.library)
        self.reports = ReportsService(self._http)




