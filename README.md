# Aryan Kumar Sinha’s portfolio

[Portfolio](https://patermars.is-a.dev/) · [Projects](https://patermars.is-a.dev/#projects)

The site uses plain HTML, CSS and JavaScript. GitHub Pages can serve it directly from the repository root without a build step.

## Local preview

Run `python3 -m http.server 8000 --bind 127.0.0.1` from this directory and open [localhost:8000](http://localhost:8000/). The contact form points to the live Formspree endpoint even during local preview.

## Layout

- `index.html` contains the homepage and project cards.
- `projects/` contains one standalone HTML page per case study.
- `assets/css/styles.css` holds the shared theme, typography and homepage styles. `projects.css` adds the case study layout.
- `assets/js/theme.js` remembers the theme across pages. Only the homepage loads `script.js` for navigation, animations and the contact form.
- `assets/images/` contains the portrait, favicon and project illustrations.
- `resume.pdf` and `CNAME` stay at the root to preserve the résumé URL and custom domain.

## Add a project

1. Copy a page in `projects/` and give it a short, lowercase filename with hyphens.
2. Update the title, description, heading, summary, tools, illustration and case study. Link to the public repository or a relevant résumé page if the code is private.
3. Copy an existing `article.project-card` in `index.html`. Update its title, description, tags, icon, link labels and destinations. The optional color class controls the accent gradient.
4. Keep paths relative. Use `projects/example.html` from the homepage and `../assets/images/example.svg` from the case study.
5. Check the card, source link and return link in both themes on a phone and a larger screen.
