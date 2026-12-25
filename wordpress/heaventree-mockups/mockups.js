/* global wp, jQuery */
(function ($) {
	'use strict';

	function el(tag, props, kids) {
		var node = Object.assign(document.createElement(tag), props || {});
		(kids || []).forEach(function (k) { node.append(k); });
		return node;
	}

	/* Build the picker inside root. onImported receives {id, url}. */
	function picker(root, onImported) {
		var status = el('p', { className: 'htmock-status' });
		var grid = el('div', { className: 'htmock-grid' });
		var search = el('input', { type: 'search', placeholder: 'Search mockups' });
		var url = el('input', { type: 'text', placeholder: 'New: website address' });
		var make = el('button', { type: 'button', className: 'button', textContent: 'Generate' });

		function fail(e) { status.textContent = e.message || 'Something went wrong.'; }

		function load() {
			status.textContent = 'Loading…';
			return wp.apiFetch({ path: 'htmock/v1/images?search=' + encodeURIComponent(search.value) }).then(function (list) {
				status.textContent = list.length ? '' : 'No mockups yet.';
				grid.replaceChildren.apply(grid, list.map(card));
			}).catch(fail);
		}

		function card(image) {
			var add = el('button', { type: 'button', className: 'button button-primary', textContent: 'Use image' });
			add.onclick = function () {
				add.disabled = true;
				add.textContent = 'Importing…';
				var post = wp.media.view.settings.post;
				wp.apiFetch({
					path: 'htmock/v1/import', method: 'POST',
					data: { url: image.url, title: image.title, filename: image.filename, post: post ? post.id : 0 }
				}).then(function (done) {
					add.textContent = 'Added to library';
					if (onImported) { onImported(done); }
				}).catch(function (e) { add.disabled = false; add.textContent = 'Use image'; fail(e); });
			};
			return el('figure', {}, [el('img', { src: image.thumb, alt: image.title, loading: 'lazy' }), el('figcaption', { textContent: image.title }), add]);
		}

		function follow(id) {
			wp.apiFetch({ path: 'htmock/v1/jobs/' + id }).then(function (job) {
				status.textContent = job.progress + ' (' + job.done + '/' + (job.total || '?') + ')';
				if (job.status === 'done') { load(); } else if (job.status !== 'failed') { setTimeout(function () { follow(id); }, 3000); }
			}).catch(fail);
		}

		make.onclick = function () {
			if (!url.value) { return; }
			status.textContent = 'Starting…';
			wp.apiFetch({ path: 'htmock/v1/generate', method: 'POST', data: { url: url.value } })
				.then(function (job) { follow(job.id); }).catch(fail);
		};
		search.onchange = load;

		root.replaceChildren(el('div', { className: 'htmock-bar' }, [search, url, make]), status, grid);
		load();
	}

	$(function () {
		var page = document.getElementById('htmock-page');
		if (page) { picker(page); }
	});

	if (!wp.media || !wp.media.view || !wp.media.view.MediaFrame) { return; }

	var Content = wp.media.View.extend({
		className: 'htmock-frame',
		render: function () {
			var frame = this.controller;
			picker(this.el, function (done) {
				// select the new attachment and return to the library so it can be inserted
				var attachment = wp.media.attachment(done.id);
				attachment.fetch().then(function () {
					var selection = frame.state().get('selection');
					if (selection) { selection.reset([attachment]); }
					var library = frame.state().get('library');
					if (library) { library.props.set({ ignore: Date.now() }); }
					frame.content.mode('browse');
				});
			});
			return this;
		}
	});

	['Post', 'Select'].forEach(function (name) {
		var Base = wp.media.view.MediaFrame[name];
		if (!Base) { return; }
		wp.media.view.MediaFrame[name] = Base.extend({
			browseRouter: function (router) {
				Base.prototype.browseRouter.apply(this, arguments);
				router.set({ htmock: { text: 'Mockups', priority: 60 } });
			},
			bindHandlers: function () {
				Base.prototype.bindHandlers.apply(this, arguments);
				this.on('content:create:htmock', function (region) {
					region.view = new Content({ controller: this });
				}, this);
			}
		});
	});
}(jQuery));
