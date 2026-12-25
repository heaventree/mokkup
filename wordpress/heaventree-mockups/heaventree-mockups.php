<?php
/**
 * Plugin Name:       Heaventree Mockups
 * Description:       Pull finished device mockups from the Heaventree Mockup Engine into the media library, posts and pages.
 * Version:           1.0.0
 * Author:            Heaventree
 * License:           GPL-3.0-or-later
 * Requires at least: 6.5
 * Requires PHP:      7.4
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

const HTMOCK_OPTION = 'htmock_settings';

function htmock_settings() {
	return wp_parse_args( get_option( HTMOCK_OPTION, array() ), array( 'url' => '', 'token' => '' ) );
}

/** Call the engine. The token stays on the server; the browser never sees it. */
function htmock_request( $method, $path, $body = null ) {
	$s = htmock_settings();
	if ( ! $s['url'] || ! $s['token'] ) {
		return new WP_Error( 'htmock_setup', 'Add the app address and token under Settings > Heaventree Mockups.', array( 'status' => 400 ) );
	}
	$response = wp_safe_remote_request(
		untrailingslashit( $s['url'] ) . '/api/' . $path,
		array(
			'method'  => $method,
			'timeout' => 60,
			'headers' => array(
				'Authorization' => 'Bearer ' . $s['token'],
				'Content-Type'  => 'application/json',
			),
			'body'    => null === $body ? null : wp_json_encode( $body ),
		)
	);
	if ( is_wp_error( $response ) ) {
		return $response;
	}
	$code = wp_remote_retrieve_response_code( $response );
	$data = json_decode( wp_remote_retrieve_body( $response ), true );
	if ( $code >= 300 ) {
		return new WP_Error( 'htmock_remote', isset( $data['detail'] ) ? $data['detail'] : "Engine error $code", array( 'status' => 502 ) );
	}
	return $data;
}

/* ---------- settings ---------- */

add_action(
	'admin_init',
	function () {
		register_setting(
			'htmock',
			HTMOCK_OPTION,
			array(
				'type'              => 'array',
				'sanitize_callback' => function ( $in ) {
					$old = htmock_settings();
					return array(
						'url'   => esc_url_raw( isset( $in['url'] ) ? trim( $in['url'] ) : '' ),
						'token' => ! empty( $in['token'] ) ? sanitize_text_field( $in['token'] ) : $old['token'],
					);
				},
			)
		);
	}
);

add_action(
	'admin_menu',
	function () {
		add_options_page(
			'Heaventree Mockups',
			'Heaventree Mockups',
			'manage_options',
			'htmock-settings',
			function () {
				$s = htmock_settings();
				?>
				<div class="wrap">
					<h1>Heaventree Mockups</h1>
					<form method="post" action="options.php">
						<?php settings_fields( 'htmock' ); ?>
						<table class="form-table">
							<tr><th><label for="htmock-url">App address</label></th>
								<td><input id="htmock-url" class="regular-text" type="url" name="<?php echo esc_attr( HTMOCK_OPTION ); ?>[url]" value="<?php echo esc_attr( $s['url'] ); ?>"></td></tr>
							<tr><th><label for="htmock-token">API token</label></th>
								<td><input id="htmock-token" class="regular-text" type="password" autocomplete="off" name="<?php echo esc_attr( HTMOCK_OPTION ); ?>[token]" placeholder="<?php echo $s['token'] ? 'Saved (leave empty to keep)' : ''; ?>"></td></tr>
						</table>
						<?php submit_button(); ?>
					</form>
				</div>
				<?php
			}
		);
		add_media_page(
			'Mockups',
			'Mockups',
			'upload_files',
			'htmock',
			function () {
				echo '<div class="wrap"><h1>Mockups</h1><div id="htmock-page"></div></div>';
			}
		);
	}
);

/* ---------- REST routes used by the script ---------- */

add_action(
	'rest_api_init',
	function () {
		$can = function () {
			return current_user_can( 'upload_files' );
		};
		register_rest_route(
			'htmock/v1',
			'/images',
			array(
				'methods'             => 'GET',
				'permission_callback' => $can,
				'callback'            => function ( $r ) {
					return htmock_request( 'GET', 'images?limit=60&search=' . rawurlencode( (string) $r['search'] ) );
				},
			)
		);
		register_rest_route(
			'htmock/v1',
			'/generate',
			array(
				'methods'             => 'POST',
				'permission_callback' => $can,
				'callback'            => function ( $r ) {
					return htmock_request(
						'POST',
						'jobs',
						array(
							'url'       => esc_url_raw( (string) $r['url'] ),
							'max_pages' => 4,
						)
					);
				},
			)
		);
		register_rest_route(
			'htmock/v1',
			'/jobs/(?P<id>[a-f0-9]{16})',
			array(
				'methods'             => 'GET',
				'permission_callback' => $can,
				'callback'            => function ( $r ) {
					return htmock_request( 'GET', 'jobs/' . $r['id'] );
				},
			)
		);
		register_rest_route(
			'htmock/v1',
			'/import',
			array(
				'methods'             => 'POST',
				'permission_callback' => $can,
				'callback'            => 'htmock_import',
			)
		);
	}
);

/** Copy one image into the media library. Only ever downloads from the configured engine. */
function htmock_import( $request ) {
	require_once ABSPATH . 'wp-admin/includes/file.php';
	require_once ABSPATH . 'wp-admin/includes/media.php';
	require_once ABSPATH . 'wp-admin/includes/image.php';

	$url  = esc_url_raw( (string) $request['url'] );
	$base = untrailingslashit( htmock_settings()['url'] ) . '/files/';
	if ( ! $base || 0 !== strpos( $url, $base ) ) {
		return new WP_Error( 'htmock_url', 'Unknown image address.', array( 'status' => 400 ) );
	}
	$tmp = download_url( $url, 90 );
	if ( is_wp_error( $tmp ) ) {
		return $tmp;
	}
	$title = sanitize_text_field( (string) $request['title'] );
	$file  = array(
		'name'     => sanitize_file_name( (string) $request['filename'] ),
		'tmp_name' => $tmp,
	);
	$id    = media_handle_sideload( $file, (int) $request['post'], $title ); // Checks the file type itself.
	if ( is_wp_error( $id ) ) {
		wp_delete_file( $tmp );
		return $id;
	}
	update_post_meta( $id, '_wp_attachment_image_alt', $title );
	return array(
		'id'  => $id,
		'url' => wp_get_attachment_url( $id ),
	);
}

/* ---------- script: Media > Mockups page and a "Mockups" tab in the media window ---------- */

function htmock_assets() {
	if ( ! current_user_can( 'upload_files' ) ) {
		return;
	}
	wp_enqueue_script( 'htmock', plugins_url( 'mockups.js', __FILE__ ), array( 'media-views', 'wp-api-fetch' ), '1.0.0', true );
	wp_enqueue_style( 'htmock', plugins_url( 'mockups.css', __FILE__ ), array(), '1.0.0' );
}
add_action(
	'admin_enqueue_scripts',
	function ( $hook ) {
		if ( in_array( $hook, array( 'post.php', 'post-new.php', 'media_page_htmock', 'site-editor.php' ), true ) ) {
			wp_enqueue_media();
			htmock_assets();
		}
	}
);
add_action( 'elementor/editor/after_enqueue_scripts', 'htmock_assets' );
