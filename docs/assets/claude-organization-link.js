// Fragment identifiers never reach the server or the page redirect plugin.
function followOrganizationLink() {
  const page = /\/guide\/clients\/claude-code\/(?:index\.html)?$/;
  if (page.test(location.pathname) &&
      location.hash === '#deliver-through-claude-organization-managed-settings') {
    location.replace(new URL('../claude-organization/', location.href));
  }
}

followOrganizationLink();
window.addEventListener('hashchange', followOrganizationLink);
