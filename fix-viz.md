claude "Fix the server switching in ~/claude/mcp-server/viz.html. There's a dropdown with id='server-switch' that lets you pick between Cortex databases. The SERVERS array should be:
- jeremy: https://cortex.fahrenheitrequited.dev
- local: http://localhost:8080  
- autonomous: https://autonomous.fahrenheitrequited.dev

When you select 'autonomous', it should fetch from that URL and render. Right now it fails and falls back to jeremy. The fallback logic in connect() catch block may be firing incorrectly, or the switchServer() function may not be wiring up correctly. Debug by reading the actual JS, trace the flow from the select onChange through switchServer() through connect() through loadData(). The viz needs at least 1 entry with embeddings to render — autonomous.fahrenheitrequited.dev/api/export-viz returns the data. Test with curl that the endpoint works, then fix the JS so switching actually loads the new data. Also make sure loadData handles tiny datasets (1-3 entries) without crashing — computeLayout and computeSubLayout need to handle entries without x/y/z coords gracefully."

