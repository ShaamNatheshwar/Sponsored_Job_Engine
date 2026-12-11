"""Global Job Search & Resume Tailoring Assistant.

Package layout
--------------
``main``          country selection engine (unchanged from phase 0)
``app``           phase 1 application: country -> roles -> job search
``mcp_client``    minimal MCP client (streamable HTTP transport)
``jobdatalake``   JobDataLake tool bindings + result parsing
``roles``         target roles, candidate stack and experience analysis
``sponsorship``   visa / relocation evidence classification
``search``        search orchestration, ranking, rendering and persistence
``env_loader``    secret loading from the environment and ``.env``
``textutils``     HTML -> text and whitespace helpers
"""

__all__ = ["__version__"]

__version__ = "1.0.0"
