try{let e=await fetch("/api/public/shop-framework/v1/cookie-compliance",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(t)})
if(200!==(await fetch("/api/public/customer/v1/consent-cookie",{headers:{"Content-Type":"application/json"},method:"POST",body:JSON.stringify(r)})).status)
return fetch("/api/public/shop-framework/v1/settings/theme-shade",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({themeShade:r})}).catch()
`https://${i}/api/v2/logs?${a.toString()}`
n=a?`/auth/v1/login?redirectUri=${r}`:`/${t}/customeraccount/login?redirectUri=${r}`;
